import json
import re
import secrets
import typer
import yaml

from raioscli.control.aws import FLOCI_PORT, FLOCI_RESOURCE_NAME
from raioscli.control.region import get_kube_namespaces, get_kube_target
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    exec_command,
    exec_interactive,
    get_secret_data,
    get_service_endpoint,
    restart_statefulset,
    run_kubectl,
    statefulset_logs,
    wait_for_statefulset_rollout,
)


POSTGRES_IMAGE = "postgres:16-alpine"
POSTGRES_PORT = 5432
POSTGRES_USER = "raios"

_NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_db_name(name: str) -> str:
    if not name or len(name) > 40 or not _NAME_PATTERN.match(name):
        print(
            "[RAIOS] Invalid database name. Use lowercase letters, numbers, "
            "and hyphens (max 40 chars), e.g. 'bank'."
        )
        raise typer.Exit(code=1)
    return name


def resource_name(name: str) -> str:
    return f"raios-db-{name}"


def secret_name(name: str) -> str:
    return f"raios-db-{name}-credentials"


def sql_database_name(name: str) -> str:
    return name.replace("-", "_")


def build_postgres_manifests(
    name: str,
    *,
    namespace: str,
    password: str,
    storage_size: str = "1Gi",
    include_secret: bool = True,
) -> str:
    """
    Build Kubernetes YAML manifests (Secret, ClusterIP Service, StatefulSet + PVC)
    for a RAIOS-managed PostgreSQL instance.
    """
    res_name = resource_name(name)
    sec_name = secret_name(name)
    pg_db = sql_database_name(name)
    host = f"{res_name}.{namespace}.svc.cluster.local"
    database_url = f"postgresql://{POSTGRES_USER}:{password}@{host}:{POSTGRES_PORT}/{pg_db}"

    labels = {
        "app": res_name,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "database",
        "raios.io/database": name,
        "raios.io/engine": "postgresql",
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
                    "POSTGRES_DB": pg_db,
                    "POSTGRES_USER": POSTGRES_USER,
                    "POSTGRES_PASSWORD": password,
                    "POSTGRES_HOST": host,
                    "POSTGRES_PORT": str(POSTGRES_PORT),
                    "DATABASE_URL": database_url,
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
                        "name": "postgres",
                        "port": POSTGRES_PORT,
                        "targetPort": "postgres",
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
                                "image": POSTGRES_IMAGE,
                                "ports": [
                                    {
                                        "name": "postgres",
                                        "containerPort": POSTGRES_PORT,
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
                                        "memory": "128Mi",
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
                                            "pg_isready -U \"$POSTGRES_USER\" -d \"$POSTGRES_DB\"",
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
                                            "pg_isready -U \"$POSTGRES_USER\" -d \"$POSTGRES_DB\"",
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
                            }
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


def _sync_db_secret_to_floci(
    name: str,
    *,
    namespace: str,
    system_namespace: str,
    context: str,
    password: str,
) -> bool:
    """
    If Floci is running in system_namespace, sync the PostgreSQL connection
    credentials to Floci Secrets Manager as `raios/db/<name>` so AWS SDK apps
    can discover the Kubernetes PostgreSQL instance via Secrets Manager.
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
    pg_db = sql_database_name(name)
    host = f"{res_name}.{namespace}.svc.cluster.local"
    secret_id = f"raios/db/{name}"
    secret_payload = json.dumps(
        {
            "engine": "postgres",
            "host": host,
            "port": POSTGRES_PORT,
            "dbname": pg_db,
            "username": POSTGRES_USER,
            "password": password,
            "url": f"postgresql://{POSTGRES_USER}:{password}@{host}:{POSTGRES_PORT}/{pg_db}",
        }
    )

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


def db_create(
    name: str,
    *,
    size: str = "1Gi",
    wait: bool = True,
    timeout: str = "180s",
) -> None:
    validate_db_name(name)
    context, system_ns, namespace = get_kube_namespaces()
    res_name = resource_name(name)
    sec_name = secret_name(name)

    existing_secret = get_secret_data(sec_name, namespace=namespace, context=context)
    if existing_secret and existing_secret.get("POSTGRES_PASSWORD"):
        password = existing_secret["POSTGRES_PASSWORD"]
        include_secret = False
        print(f"[RAIOS] Reusing existing credentials secret '{sec_name}'.")
    else:
        password = secrets.token_urlsafe(18)
        include_secret = True

    manifest_yaml = build_postgres_manifests(
        name,
        namespace=namespace,
        password=password,
        storage_size=size,
        include_secret=include_secret,
    )

    result = apply_manifest_yaml(manifest_yaml, namespace=namespace, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for PostgreSQL '{name}' (statefulset/{res_name}) to become ready...")
        rollout = wait_for_statefulset_rollout(
            res_name,
            namespace=namespace,
            context=context,
            timeout=timeout,
        )
        if not _print_result(rollout):
            raise typer.Exit(code=1)

    synced = _sync_db_secret_to_floci(
        name,
        namespace=namespace,
        system_namespace=system_ns,
        context=context,
        password=password,
    )

    endpoint = get_service_endpoint(res_name, namespace=namespace, context=context)
    print(f"[RAIOS] Database ready: {name} (statefulset/{res_name} in {namespace})")
    if endpoint:
        print(f"[RAIOS] Endpoint      : {endpoint}")
    if synced:
        print(f"[RAIOS] AWS Secret    : raios/db/{name} (Floci Secrets Manager)")
    print(f"[RAIOS] Credentials   : run 'raios db credentials {name}'")


def db_list() -> None:
    context, namespace = get_kube_target()
    result = run_kubectl(
        "get",
        "statefulsets",
        "-n",
        namespace,
        "-l",
        "raios.io/resource-type=database",
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(result):
        raise typer.Exit(code=1)


def db_status(name: str) -> None:
    validate_db_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)

    sts = run_kubectl(
        "get",
        "statefulset",
        res_name,
        "-n",
        namespace,
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(sts):
        raise typer.Exit(code=1)

    pvc = run_kubectl(
        "get",
        "pvc",
        "-n",
        namespace,
        "-l",
        f"raios.io/database={name}",
        context=context,
    )
    if pvc.returncode == 0 and pvc.stdout.strip():
        print()
        print("Persistent Storage:")
        print(pvc.stdout.strip())

    endpoint = get_service_endpoint(res_name, namespace=namespace, context=context)
    if endpoint:
        print()
        print(f"Endpoint: {endpoint}")


def db_credentials(name: str) -> None:
    validate_db_name(name)
    context, namespace = get_kube_target()
    sec_name = secret_name(name)

    data = get_secret_data(sec_name, namespace=namespace, context=context)
    if not data:
        print(f"[RAIOS] Credentials not found for database '{name}' (secret/{sec_name}).")
        raise typer.Exit(code=1)

    print()
    print(f"RAIOS DATABASE CREDENTIALS ({name})")
    print("-" * 50)
    print(f"Host         : {data.get('POSTGRES_HOST', '')}")
    print(f"Port         : {data.get('POSTGRES_PORT', str(POSTGRES_PORT))}")
    print(f"Database     : {data.get('POSTGRES_DB', sql_database_name(name))}")
    print(f"Username     : {data.get('POSTGRES_USER', POSTGRES_USER)}")
    print(f"Password     : {data.get('POSTGRES_PASSWORD', '')}")
    print(f"DATABASE_URL : {data.get('DATABASE_URL', '')}")
    print()


def db_connect(name: str) -> None:
    validate_db_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)
    sec_name = secret_name(name)

    data = get_secret_data(sec_name, namespace=namespace, context=context)
    if not data:
        print(f"[RAIOS] Credentials not found for database '{name}'. Is it created?")
        raise typer.Exit(code=1)

    user = data.get("POSTGRES_USER", POSTGRES_USER)
    pg_db = data.get("POSTGRES_DB", sql_database_name(name))

    print(f"[RAIOS] Connecting to PostgreSQL '{name}' as '{user}'...")
    code = exec_interactive(
        f"statefulset/{res_name}",
        ["psql", "-U", user, "-d", pg_db],
        namespace=namespace,
        context=context,
    )
    if code != 0:
        raise typer.Exit(code=code)


def db_logs(name: str, *, tail: int = 100) -> None:
    validate_db_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)

    result = statefulset_logs(
        res_name,
        namespace=namespace,
        context=context,
        tail=tail,
    )
    if not _print_result(result):
        raise typer.Exit(code=1)


def db_restart(name: str, *, wait: bool = True, timeout: str = "180s") -> None:
    validate_db_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)

    result = restart_statefulset(res_name, namespace=namespace, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)

    if wait:
        rollout = wait_for_statefulset_rollout(
            res_name,
            namespace=namespace,
            context=context,
            timeout=timeout,
        )
        if not _print_result(rollout):
            raise typer.Exit(code=1)

    print(f"[RAIOS] Database restarted: {name}")


def db_delete(name: str, *, delete_data: bool = False) -> None:
    validate_db_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)
    sec_name = secret_name(name)

    sts_del = run_kubectl(
        "delete",
        "statefulset",
        res_name,
        "-n",
        namespace,
        "--ignore-not-found=true",
        context=context,
    )
    if not _print_result(sts_del):
        raise typer.Exit(code=1)

    svc_del = run_kubectl(
        "delete",
        "service",
        res_name,
        "-n",
        namespace,
        "--ignore-not-found=true",
        context=context,
    )
    if not _print_result(svc_del):
        raise typer.Exit(code=1)

    if delete_data:
        pvc_del = run_kubectl(
            "delete",
            "pvc",
            "-n",
            namespace,
            "-l",
            f"raios.io/database={name}",
            "--ignore-not-found=true",
            context=context,
        )
        if not _print_result(pvc_del):
            raise typer.Exit(code=1)

        sec_del = run_kubectl(
            "delete",
            "secret",
            sec_name,
            "-n",
            namespace,
            "--ignore-not-found=true",
            context=context,
        )
        if not _print_result(sec_del):
            raise typer.Exit(code=1)

        print(f"[RAIOS] Database deleted with persistent data: {name}")
    else:
        print(
            f"[RAIOS] Database compute removed: {name} "
            "(PVC and credentials preserved; pass --delete-data to remove data)"
        )
