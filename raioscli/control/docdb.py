import json
import re
import secrets
import shutil
import socket
import subprocess
import time
import typer
import yaml

from raioscli.control.aws import FLOCI_PORT, FLOCI_RESOURCE_NAME
from raioscli.control.region import get_kube_namespaces, get_kube_target
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    exec_command,
    get_secret_data,
    get_service_endpoint,
    restart_statefulset,
    run_kubectl,
    statefulset_logs,
    wait_for_statefulset_rollout,
)


FERRETDB_IMAGE = "ghcr.io/ferretdb/ferretdb:2"
DOCUMENTDB_POSTGRES_IMAGE = "ghcr.io/ferretdb/postgres-documentdb:17"
FERRETDB_PORT = 27017
DOCUMENTDB_POSTGRES_PORT = 5432
DOCDB_USER = "raios"

_NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_docdb_name(name: str) -> str:
    if not name or len(name) > 40 or not _NAME_PATTERN.match(name):
        print(
            "[RAIOS] Invalid document database name. Use lowercase letters, numbers, "
            "and hyphens (max 40 chars), e.g. 'catalog'."
        )
        raise typer.Exit(code=1)
    return name


def resource_name(name: str) -> str:
    return f"raios-docdb-{name}"


def secret_name(name: str) -> str:
    return f"raios-docdb-{name}-credentials"


def mongo_database_name(name: str) -> str:
    return name.replace("-", "_")


def build_ferretdb_manifests(
    name: str,
    *,
    namespace: str,
    password: str,
    storage_size: str = "1Gi",
    include_secret: bool = True,
) -> str:
    """
    Build Kubernetes YAML manifests (Secret, ClusterIP Service, 2-container
    StatefulSet with FerretDB v2 + PostgreSQL DocumentDB backend + PVC) for a
    RAIOS-managed MongoDB-compatible document database.
    """
    res_name = resource_name(name)
    sec_name = secret_name(name)
    doc_db = mongo_database_name(name)
    host = f"{res_name}.{namespace}.svc.cluster.local"
    pg_url = f"postgres://{DOCDB_USER}:{password}@127.0.0.1:{DOCUMENTDB_POSTGRES_PORT}/postgres"
    mongodb_uri = f"mongodb://{DOCDB_USER}:{password}@{host}:{FERRETDB_PORT}/{doc_db}"

    labels = {
        "app": res_name,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "docdb",
        "raios.io/docdb": name,
        "raios.io/engine": "ferretdb",
    }

    docs: list[dict] = []

    if include_secret:
        docs.append(
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {
                    "name": sec_name,
                    "namespace": namespace,
                    "labels": labels,
                },
                "type": "Opaque",
                "stringData": {
                    "POSTGRES_DB": "postgres",
                    "POSTGRES_USER": DOCDB_USER,
                    "POSTGRES_PASSWORD": password,
                    "FERRETDB_POSTGRESQL_URL": pg_url,
                    "DOCDB_DATABASE": doc_db,
                    "DOCDB_HOST": host,
                    "DOCDB_PORT": str(FERRETDB_PORT),
                    "MONGODB_URI": mongodb_uri,
                },
            }
        )

    docs.append(
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": res_name,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": {
                "type": "ClusterIP",
                "selector": {"app": res_name},
                "ports": [
                    {
                        "name": "mongodb",
                        "port": FERRETDB_PORT,
                        "targetPort": "mongodb",
                    }
                ],
            },
        }
    )

    docs.append(
        {
            "apiVersion": "apps/v1",
            "kind": "StatefulSet",
            "metadata": {
                "name": res_name,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": {
                "serviceName": res_name,
                "replicas": 1,
                "selector": {"matchLabels": {"app": res_name}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "name": "postgres",
                                "image": DOCUMENTDB_POSTGRES_IMAGE,
                                "ports": [
                                    {
                                        "name": "postgres",
                                        "containerPort": DOCUMENTDB_POSTGRES_PORT,
                                    }
                                ],
                                "env": [
                                    {
                                        "name": "PGDATA",
                                        "value": "/var/lib/postgresql/data/pgdata",
                                    }
                                ],
                                "envFrom": [
                                    {
                                        "secretRef": {
                                            "name": sec_name,
                                        }
                                    }
                                ],
                                "resources": {
                                    "requests": {
                                        "cpu": "100m",
                                        "memory": "192Mi",
                                    },
                                    "limits": {
                                        "cpu": "500m",
                                        "memory": "512Mi",
                                    },
                                },
                                "readinessProbe": {
                                    "exec": {
                                        "command": [
                                            "sh",
                                            "-c",
                                            'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
                                        ]
                                    },
                                    "initialDelaySeconds": 5,
                                    "periodSeconds": 10,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "livenessProbe": {
                                    "exec": {
                                        "command": [
                                            "sh",
                                            "-c",
                                            'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
                                        ]
                                    },
                                    "initialDelaySeconds": 20,
                                    "periodSeconds": 15,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "volumeMounts": [
                                    {
                                        "name": "data",
                                        "mountPath": "/var/lib/postgresql/data",
                                    }
                                ],
                            },
                            {
                                "name": "ferretdb",
                                "image": FERRETDB_IMAGE,
                                "ports": [
                                    {
                                        "name": "mongodb",
                                        "containerPort": FERRETDB_PORT,
                                    }
                                ],
                                "env": [
                                    {
                                        "name": "FERRETDB_LISTEN_ADDR",
                                        "value": f":{FERRETDB_PORT}",
                                    },
                                    {
                                        "name": "FERRETDB_TELEMETRY",
                                        "value": "disable",
                                    },
                                ],
                                "envFrom": [
                                    {
                                        "secretRef": {
                                            "name": sec_name,
                                        }
                                    }
                                ],
                                "resources": {
                                    "requests": {
                                        "cpu": "100m",
                                        "memory": "128Mi",
                                    },
                                    "limits": {
                                        "cpu": "500m",
                                        "memory": "384Mi",
                                    },
                                },
                                "readinessProbe": {
                                    "tcpSocket": {"port": FERRETDB_PORT},
                                    "initialDelaySeconds": 8,
                                    "periodSeconds": 10,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "livenessProbe": {
                                    "tcpSocket": {"port": FERRETDB_PORT},
                                    "initialDelaySeconds": 20,
                                    "periodSeconds": 15,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                            },
                        ]
                    },
                },
                "volumeClaimTemplates": [
                    {
                        "metadata": {
                            "name": "data",
                            "labels": labels,
                        },
                        "spec": {
                            "accessModes": ["ReadWriteOnce"],
                            "resources": {
                                "requests": {
                                    "storage": storage_size,
                                }
                            },
                        },
                    }
                ],
            },
        }
    )

    return yaml.safe_dump_all(docs, sort_keys=False)


def _print_result(result) -> bool:
    if result.stdout:
        print(result.stdout.strip())
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        return False
    return True


def _sync_docdb_secret_to_floci(
    name: str,
    *,
    namespace: str,
    system_namespace: str,
    context: str,
    password: str,
) -> bool:
    """
    If Floci is running in system_namespace, sync the FerretDB connection
    credentials to Floci Secrets Manager as `raios/docdb/<name>`.
    """
    check = run_kubectl(
        "get",
        "deployment",
        FLOCI_RESOURCE_NAME,
        "-n",
        system_namespace,
        context=context,
    )
    if check.returncode != 0:
        return False

    res_name = resource_name(name)
    doc_db = mongo_database_name(name)
    host = f"{res_name}.{namespace}.svc.cluster.local"
    secret_payload = json.dumps(
        {
            "engine": "ferretdb",
            "protocol": "mongodb",
            "host": host,
            "port": FERRETDB_PORT,
            "database": doc_db,
            "username": DOCDB_USER,
            "password": password,
            "mongodb_uri": f"mongodb://{DOCDB_USER}:{password}@{host}:{FERRETDB_PORT}/{doc_db}",
        }
    )
    secret_id = f"raios/docdb/{name}"
    endpoint = f"http://127.0.0.1:{FLOCI_PORT}"
    script = (
        'SECRET_VAL="$(cat)" && '
        'if aws --endpoint-url "$1" secretsmanager describe-secret --secret-id "$2" >/dev/null 2>&1; then '
        '  aws --endpoint-url "$1" secretsmanager put-secret-value --secret-id "$2" --secret-string "$SECRET_VAL" >/dev/null; '
        'else '
        '  aws --endpoint-url "$1" secretsmanager create-secret --name "$2" --secret-string "$SECRET_VAL" >/dev/null; '
        'fi'
    )
    res = exec_command(
        f"deployment/{FLOCI_RESOURCE_NAME}",
        ["sh", "-c", script, "raios-sm", endpoint, secret_id],
        namespace=system_namespace,
        context=context,
        container="awscli",
        input_text=secret_payload,
    )
    return res.returncode == 0


def docdb_create(
    name: str,
    *,
    size: str = "1Gi",
    wait: bool = True,
    timeout: int | str = "240s",
) -> None:
    validate_docdb_name(name)
    context, system_namespace, namespace = get_kube_namespaces()
    res_name = resource_name(name)
    sec_name = secret_name(name)

    existing_secret = get_secret_data(sec_name, namespace=namespace, context=context)
    if existing_secret and existing_secret.get("POSTGRES_PASSWORD"):
        password = existing_secret["POSTGRES_PASSWORD"]
        include_secret = False
    else:
        password = secrets.token_urlsafe(18)
        include_secret = True

    manifest = build_ferretdb_manifests(
        name,
        namespace=namespace,
        password=password,
        storage_size=size,
        include_secret=include_secret,
    )

    result = apply_manifest_yaml(manifest, namespace=namespace, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)

    timeout_str = f"{timeout}s" if isinstance(timeout, int) else str(timeout)
    if wait:
        print(
            f"[RAIOS] Waiting for FerretDB '{name}' (statefulset/{res_name}) to become ready..."
        )
        rollout = wait_for_statefulset_rollout(
            res_name,
            namespace=namespace,
            context=context,
            timeout=timeout_str,
        )
        if not _print_result(rollout):
            raise typer.Exit(code=1)

    endpoint = get_service_endpoint(res_name, namespace=namespace, context=context)
    dns = f"{res_name}.{namespace}.svc.cluster.local:{FERRETDB_PORT}"

    print(f"[RAIOS] Document DB ready: {name} (FerretDB v2 + DocumentDB, statefulset/{res_name})")
    print(f"[RAIOS] MongoDB Endpoint : {endpoint or dns}")
    print(f"[RAIOS] Host Port-Forward: kubectl -n {namespace} port-forward svc/{res_name} 27017:27017")
    print(f"[RAIOS] Credentials      : run 'raios docdb credentials {name}'")

    if _sync_docdb_secret_to_floci(
        name,
        namespace=namespace,
        system_namespace=system_namespace,
        context=context,
        password=password,
    ):
        print(f"[RAIOS] Floci Secret     : synced to Secrets Manager as 'raios/docdb/{name}'")


def docdb_list() -> None:
    context, namespace = get_kube_target()
    result = run_kubectl(
        "get",
        "statefulsets",
        "-n",
        namespace,
        "-l",
        "raios.io/resource-type=docdb",
        "-o",
        "json",
        context=context,
    )
    if result.returncode != 0:
        _print_result(result)
        raise typer.Exit(code=1)

    data = json.loads(result.stdout or "{}")
    items = data.get("items") or []

    print("\nRAIOS DOCUMENT DATABASES (FerretDB v2 — MongoDB-Compatible)")
    print("----------------------------------------------------------------------------")
    if not items:
        print("No document databases found. Create one with: raios docdb create catalog\n")
        return

    print(f"{'Name':<18}{'Engine':<14}{'Ready':<10}{'Storage':<12}{'Endpoint'}")
    print("----------------------------------------------------------------------------")
    for item in items:
        meta = item.get("metadata") or {}
        labels = meta.get("labels") or {}
        spec = item.get("spec") or {}
        status = item.get("status") or {}

        name = labels.get("raios.io/docdb") or meta.get("name", "")
        engine = labels.get("raios.io/engine", "ferretdb")
        ready = f"{status.get('readyReplicas', 0)}/{spec.get('replicas', 1)}"
        vcts = spec.get("volumeClaimTemplates") or []
        storage = "1Gi"
        if vcts:
            storage = (
                vcts[0]
                .get("spec", {})
                .get("resources", {})
                .get("requests", {})
                .get("storage", "1Gi")
            )
        endpoint = f"{meta.get('name')}.{namespace}.svc.cluster.local:{FERRETDB_PORT}"
        print(f"{name:<18}{engine:<14}{ready:<10}{storage:<12}{endpoint}")
    print("")


def docdb_status(name: str) -> None:
    validate_docdb_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)

    sts = run_kubectl(
        "get",
        "statefulset",
        res_name,
        "-n",
        namespace,
        "-o",
        "json",
        context=context,
    )
    if sts.returncode != 0:
        print(f"[RAIOS] Document DB '{name}' not found in namespace '{namespace}'.")
        raise typer.Exit(code=1)

    obj = json.loads(sts.stdout)
    spec = obj.get("spec") or {}
    status = obj.get("status") or {}
    endpoint = get_service_endpoint(res_name, namespace=namespace, context=context)

    pvc = run_kubectl(
        "get",
        "pvc",
        f"data-{res_name}-0",
        "-n",
        namespace,
        "-o",
        "json",
        context=context,
    )
    pvc_phase = "Unknown"
    pvc_cap = "Unknown"
    if pvc.returncode == 0 and pvc.stdout.strip():
        pvc_obj = json.loads(pvc.stdout)
        pvc_phase = pvc_obj.get("status", {}).get("phase", "Unknown")
        pvc_cap = pvc_obj.get("status", {}).get("capacity", {}).get("storage", "Unknown")

    print(f"\nRAIOS DOCUMENT DB STATUS ({name})")
    print("--------------------------------------------------")
    print(f"Engine          : FerretDB v2 + DocumentDB (MongoDB API)")
    print(f"StatefulSet     : {res_name} (namespace: {namespace})")
    print(f"Ready Replicas  : {status.get('readyReplicas', 0)}/{spec.get('replicas', 1)}")
    print(f"Cluster Service : {endpoint or f'{res_name}.{namespace}.svc.cluster.local:{FERRETDB_PORT}'}")
    print(f"Host Port-Fwd   : kubectl -n {namespace} port-forward svc/{res_name} 27017:27017")
    print(f"PVC             : data-{res_name}-0 ({pvc_phase}, {pvc_cap})")
    print("")


def docdb_credentials(name: str, *, as_json: bool = False) -> None:
    validate_docdb_name(name)
    context, namespace = get_kube_target()
    data = get_secret_data(secret_name(name), namespace=namespace, context=context)
    if not data:
        print(f"[RAIOS] Credentials not found for document DB '{name}' in namespace '{namespace}'.")
        raise typer.Exit(code=1)

    payload = {
        "name": name,
        "engine": "ferretdb",
        "protocol": "mongodb",
        "host": data.get("DOCDB_HOST"),
        "port": int(data.get("DOCDB_PORT", FERRETDB_PORT)),
        "database": data.get("DOCDB_DATABASE"),
        "username": data.get("POSTGRES_USER"),
        "password": data.get("POSTGRES_PASSWORD"),
        "mongodb_uri": data.get("MONGODB_URI"),
    }

    if as_json:
        print(json.dumps(payload, indent=2))
        return

    print(f"\nRAIOS DOCUMENT DB CREDENTIALS ({name})")
    print("--------------------------------------------------")
    print(f"Engine       : FerretDB v2 (MongoDB wire protocol)")
    print(f"Host         : {payload['host']}")
    print(f"Port         : {payload['port']}")
    print(f"Database     : {payload['database']}")
    print(f"Username     : {payload['username']}")
    print(f"Password     : {payload['password']}")
    print(f"MongoDB URI  : {payload['mongodb_uri']}")
    print("")


def docdb_connect(name: str, *, sql: bool = False) -> None:
    """
    Open an interactive shell to a FerretDB document database.
    By default opens `mongosh` (using local mongosh + port-forward if installed,
    or an ephemeral in-cluster `mongo:8` pod). With `--sql`, opens `psql` on the
    underlying PostgreSQL DocumentDB container.
    """
    validate_docdb_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)
    data = get_secret_data(secret_name(name), namespace=namespace, context=context)
    if not data:
        print(f"[RAIOS] Document DB '{name}' credentials not found in namespace '{namespace}'.")
        raise typer.Exit(code=1)

    if sql:
        user = data.get("POSTGRES_USER", DOCDB_USER)
        pg_db = data.get("POSTGRES_DB", "postgres")
        print(f"[RAIOS] Connecting to DocumentDB PostgreSQL backend for '{name}'...")
        cmd = [
            "kubectl",
            "--context",
            context,
            "exec",
            "-it",
            f"statefulset/{res_name}",
            "-c",
            "postgres",
            "-n",
            namespace,
            "--",
            "psql",
            "-U",
            user,
            "-d",
            pg_db,
        ]
        rc = subprocess.call(cmd)
        if rc != 0:
            raise typer.Exit(code=rc)
        return

    user = data.get("POSTGRES_USER", DOCDB_USER)
    password = data.get("POSTGRES_PASSWORD", "")
    doc_db = data.get("DOCDB_DATABASE", mongo_database_name(name))
    cluster_uri = data.get(
        "MONGODB_URI",
        f"mongodb://{user}:{password}@{res_name}.{namespace}.svc.cluster.local:{FERRETDB_PORT}/{doc_db}",
    )

    local_mongosh = shutil.which("mongosh")
    if local_mongosh:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            local_port = s.getsockname()[1]

        pf = subprocess.Popen(
            [
                "kubectl",
                "--context",
                context,
                "-n",
                namespace,
                "port-forward",
                f"svc/{res_name}",
                f"{local_port}:{FERRETDB_PORT}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 10.0
            while time.time() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", local_port), timeout=0.5):
                        break
                except OSError:
                    time.sleep(0.2)
            local_uri = f"mongodb://{user}:{password}@127.0.0.1:{local_port}/{doc_db}"
            print(f"[RAIOS] Connected to FerretDB '{name}' via local mongosh (port {local_port})...")
            rc = subprocess.call([local_mongosh, local_uri])
            if rc != 0:
                raise typer.Exit(code=rc)
        finally:
            pf.terminate()
            try:
                pf.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pf.kill()
        return

    pod_name = f"raios-mongosh-{name}-{secrets.token_hex(2)}"
    print(f"[RAIOS] Opening in-cluster mongosh session to FerretDB '{name}'...")
    cmd = [
        "kubectl",
        "--context",
        context,
        "run",
        pod_name,
        "--rm",
        "-it",
        "--restart=Never",
        "--image=mongo:8",
        "-n",
        namespace,
        "--",
        "mongosh",
        cluster_uri,
    ]
    rc = subprocess.call(cmd)
    if rc != 0:
        raise typer.Exit(code=rc)


def docdb_logs(name: str, *, tail: int = 100, container: str = "ferretdb") -> None:
    validate_docdb_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)
    result = run_kubectl(
        "logs",
        f"statefulset/{res_name}",
        "-c",
        container,
        "-n",
        namespace,
        f"--tail={tail}",
        context=context,
    )
    if not _print_result(result):
        raise typer.Exit(code=1)


def docdb_restart(name: str) -> None:
    validate_docdb_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)
    result = restart_statefulset(res_name, namespace=namespace, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)
    print(f"[RAIOS] Restarted document DB '{name}'.")


def docdb_delete(name: str, *, delete_data: bool = False) -> None:
    validate_docdb_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)
    sec_name = secret_name(name)

    for kind, target in (
        ("statefulset", res_name),
        ("service", res_name),
        ("secret", sec_name),
    ):
        res = run_kubectl(
            "delete",
            kind,
            target,
            "-n",
            namespace,
            "--ignore-not-found=true",
            context=context,
        )
        _print_result(res)

    if delete_data:
        pvc_res = run_kubectl(
            "delete",
            "pvc",
            f"data-{res_name}-0",
            "-n",
            namespace,
            "--ignore-not-found=true",
            context=context,
        )
        _print_result(pvc_res)
        print(f"[RAIOS] Deleted document DB '{name}' and its persistent volume.")
    else:
        print(
            f"[RAIOS] Deleted document DB '{name}'. Persistent volume 'data-{res_name}-0' "
            "was preserved (use --delete-data to remove)."
        )


def docdb_insights_data(name: str) -> dict:
    """
    Collect on-demand DocumentDB / FerretDB v2 Performance Insights from the
    underlying PostgreSQL 17 + DocumentDB container (0 MiB extra RAM).
    """
    from raioscli.control.db import _PG_INSIGHTS_SQL

    validate_docdb_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)
    sec_data = get_secret_data(secret_name(name), namespace=namespace, context=context) or {}
    user = sec_data.get("POSTGRES_USER") or DOCDB_USER
    pg_db = sec_data.get("POSTGRES_DB") or "postgres"

    res = exec_command(
        f"statefulset/{res_name}",
        ["psql", "-U", user, "-d", pg_db, "-t", "-A", "-c", _PG_INSIGHTS_SQL],
        namespace=namespace,
        context=context,
        container="postgres",
    )
    if res.returncode != 0 or not (res.stdout or "").strip():
        err = (res.stderr or res.stdout or "DocumentDB pod is not ready").strip()
        raise RuntimeError(f"Failed to query Performance Insights for '{name}': {err}")

    raw = (res.stdout or "").strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise RuntimeError(f"Unexpected Performance Insights output for '{name}': {raw[:200]}")
    payload = json.loads(raw[start : end + 1])
    payload["name"] = name
    payload["database"] = pg_db
    payload["resource"] = res_name
    payload["engine"] = "ferretdb-documentdb"
    return payload


def docdb_insights(name: str) -> None:
    try:
        data = docdb_insights_data(name)
    except Exception as exc:
        print(f"[RAIOS] {exc}")
        raise typer.Exit(code=1)

    st = data.get("stats") or {}
    conns = data.get("connections") or {}
    uptime_s = int(data.get("uptime_seconds") or 0)
    hrs, rem = divmod(uptime_s, 3600)
    mins, secs = divmod(rem, 60)

    print(f"\nRAIOS DOCUMENTDB PERFORMANCE INSIGHTS — {data['name']} (FerretDB v2 / PG {data.get('version', '?')})")
    print("----------------------------------------------------------------------------")
    print(f"Database Size     : {data.get('db_size_pretty', '0 bytes')}   |   Uptime: {hrs}h {mins}m {secs}s")
    print(
        f"Connections       : {conns.get('total', 0)}/{data.get('max_connections', 100)} "
        f"(active={conns.get('active', 0)}, idle={conns.get('idle', 0)}, "
        f"waiting={conns.get('waiting', 0)})"
    )
    print(
        f"Cache Hit Ratio   : {st.get('cache_hit_ratio', 100.0)}%   |   "
        f"Commits: {st.get('xact_commit', 0)}   |   Rollbacks: {st.get('xact_rollback', 0)}   |   "
        f"Deadlocks: {st.get('deadlocks', 0)}"
    )

    tables = data.get("top_tables") or []
    print("\nTOP COLLECTIONS / TABLES")
    print("----------------------------------------------------------------------------")
    if not tables:
        print("No collections created yet.")
    else:
        print(f"{'Table / Collection':<28}{'Size':<12}{'Live':<10}{'Dead':<10}{'Seq':<8}{'Idx'}")
        for t in tables:
            print(
                f"{str(t.get('table_name', '')):<28}{str(t.get('total_size', '')):<12}"
                f"{str(t.get('live_rows', 0)):<10}{str(t.get('dead_rows', 0)):<10}"
                f"{str(t.get('seq_scan', 0)):<8}{t.get('idx_scan', 0)}"
            )
    print("")
