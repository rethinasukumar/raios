from pathlib import Path
import re
import secrets
import typer
import yaml

from raioscli.control.region import get_kube_target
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


REDIS_IMAGE = "redis:7-alpine"
REDIS_PORT = 6379

_NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_queue_name(name: str) -> str:
    if not name or len(name) > 40 or not _NAME_PATTERN.match(name):
        print(
            "[RAIOS] Invalid queue name. Use lowercase letters, numbers, "
            "and hyphens (max 40 chars), e.g. 'transactions'."
        )
        raise typer.Exit(code=1)
    return name


def resource_name(name: str) -> str:
    return f"raios-queue-{name}"


def secret_name(name: str) -> str:
    return f"raios-queue-{name}-credentials"


def queue_key(name: str) -> str:
    return f"raios:queue:{name}"


def build_redis_queue_manifests(
    name: str,
    *,
    namespace: str,
    password: str,
    persist: bool = True,
    storage_size: str = "512Mi",
    include_secret: bool = True,
) -> str:
    """
    Build Kubernetes YAML manifests (Secret, ClusterIP Service, StatefulSet + optional PVC)
    for a RAIOS-managed Redis queue.
    """
    res_name = resource_name(name)
    sec_name = secret_name(name)
    key = queue_key(name)
    host = f"{res_name}.{namespace}.svc.cluster.local"
    redis_url = f"redis://:{password}@{host}:{REDIS_PORT}/0"

    labels = {
        "app": res_name,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "queue",
        "raios.io/queue": name,
        "raios.io/engine": "redis",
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
                    "REDIS_PASSWORD": password,
                    "REDIS_HOST": host,
                    "REDIS_PORT": str(REDIS_PORT),
                    "REDIS_URL": redis_url,
                    "QUEUE_KEY": key,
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
                        "name": "redis",
                        "port": REDIS_PORT,
                        "targetPort": "redis",
                    }
                ],
            },
        }
    )

    if persist:
        server_cmd = 'exec redis-server --requirepass "$REDIS_PASSWORD" --appendonly yes --dir /data'
    else:
        server_cmd = 'exec redis-server --requirepass "$REDIS_PASSWORD" --save "" --appendonly no'

    container: dict = {
        "name": "redis",
        "image": REDIS_IMAGE,
        "command": ["sh", "-c", server_cmd],
        "ports": [
            {
                "name": "redis",
                "containerPort": REDIS_PORT,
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
                "cpu": "50m",
                "memory": "64Mi",
            },
            "limits": {
                "cpu": "250m",
                "memory": "256Mi",
            },
        },
        "readinessProbe": {
            "exec": {
                "command": [
                    "sh",
                    "-c",
                    'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli ping | grep -q PONG',
                ]
            },
            "initialDelaySeconds": 3,
            "periodSeconds": 5,
        },
        "livenessProbe": {
            "exec": {
                "command": [
                    "sh",
                    "-c",
                    'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli ping | grep -q PONG',
                ]
            },
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
        },
        "volumeMounts": [
            {
                "name": "data",
                "mountPath": "/data",
            }
        ],
    }

    sts_spec: dict = {
        "serviceName": res_name,
        "replicas": 1,
        "selector": {"matchLabels": {"app": res_name}},
        "template": {
            "metadata": {"labels": labels},
            "spec": {
                "containers": [container],
            },
        },
    }

    if persist:
        sts_spec["volumeClaimTemplates"] = [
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
        ]
    else:
        sts_spec["template"]["spec"]["volumes"] = [
            {
                "name": "data",
                "emptyDir": {},
            }
        ]

    docs.append(
        {
            "apiVersion": "apps/v1",
            "kind": "StatefulSet",
            "metadata": {
                "name": res_name,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": sts_spec,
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


def _resolve_payload(message_or_path: str) -> str:
    candidate = Path(message_or_path)
    if candidate.is_file():
        return candidate.read_text(encoding="utf-8")
    return message_or_path


def queue_create(
    name: str,
    *,
    persist: bool = True,
    size: str = "512Mi",
    wait: bool = True,
    timeout: str = "120s",
) -> None:
    validate_queue_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)
    sec_name = secret_name(name)

    existing_secret = get_secret_data(sec_name, namespace=namespace, context=context)
    if existing_secret and existing_secret.get("REDIS_PASSWORD"):
        password = existing_secret["REDIS_PASSWORD"]
        include_secret = False
        print(f"[RAIOS] Reusing existing credentials secret '{sec_name}'.")
    else:
        password = secrets.token_urlsafe(18)
        include_secret = True

    manifest_yaml = build_redis_queue_manifests(
        name,
        namespace=namespace,
        password=password,
        persist=persist,
        storage_size=size,
        include_secret=include_secret,
    )

    result = apply_manifest_yaml(manifest_yaml, namespace=namespace, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for Redis queue '{name}' (statefulset/{res_name}) to become ready...")
        rollout = wait_for_statefulset_rollout(
            res_name,
            namespace=namespace,
            context=context,
            timeout=timeout,
        )
        if not _print_result(rollout):
            raise typer.Exit(code=1)

    endpoint = get_service_endpoint(res_name, namespace=namespace, context=context)
    mode = f"persistent ({size})" if persist else "ephemeral"
    print(f"[RAIOS] Queue ready : {name} ({mode}, statefulset/{res_name} in {namespace})")
    if endpoint:
        print(f"[RAIOS] Endpoint    : {endpoint}")
    print(f"[RAIOS] Credentials : run 'raios queue credentials {name}'")


def queue_list() -> None:
    context, namespace = get_kube_target()
    result = run_kubectl(
        "get",
        "statefulsets",
        "-n",
        namespace,
        "-l",
        "raios.io/resource-type=queue",
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(result):
        raise typer.Exit(code=1)


def queue_status(name: str) -> None:
    validate_queue_name(name)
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

    depth = exec_command(
        f"statefulset/{res_name}",
        ["sh", "-c", 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --raw LLEN "$QUEUE_KEY"'],
        namespace=namespace,
        context=context,
    )
    if depth.returncode == 0 and depth.stdout.strip():
        print()
        print(f"Queued Messages : {depth.stdout.strip()}")

    pvc = run_kubectl(
        "get",
        "pvc",
        "-n",
        namespace,
        "-l",
        f"raios.io/queue={name}",
        context=context,
    )
    if pvc.returncode == 0 and pvc.stdout.strip() and "No resources found" not in pvc.stdout:
        print()
        print("Persistent Storage:")
        print(pvc.stdout.strip())

    endpoint = get_service_endpoint(res_name, namespace=namespace, context=context)
    if endpoint:
        print()
        print(f"Endpoint: {endpoint}")


def queue_credentials(name: str) -> None:
    validate_queue_name(name)
    context, namespace = get_kube_target()
    sec_name = secret_name(name)

    data = get_secret_data(sec_name, namespace=namespace, context=context)
    if not data:
        print(f"[RAIOS] Credentials not found for queue '{name}' (secret/{sec_name}).")
        raise typer.Exit(code=1)

    print()
    print(f"RAIOS QUEUE CREDENTIALS ({name})")
    print("-" * 50)
    print(f"Host      : {data.get('REDIS_HOST', '')}")
    print(f"Port      : {data.get('REDIS_PORT', str(REDIS_PORT))}")
    print(f"Queue Key : {data.get('QUEUE_KEY', queue_key(name))}")
    print(f"Password  : {data.get('REDIS_PASSWORD', '')}")
    print(f"REDIS_URL : {data.get('REDIS_URL', '')}")
    print()


def queue_send(name: str, message: str) -> None:
    validate_queue_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)
    payload = _resolve_payload(message)

    result = exec_command(
        f"statefulset/{res_name}",
        ["sh", "-c", 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --raw -x RPUSH "$QUEUE_KEY"'],
        namespace=namespace,
        context=context,
        input_text=payload,
    )
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        raise typer.Exit(code=1)

    depth = result.stdout.strip()
    print(f"[RAIOS] Message enqueued to '{name}' (queue depth: {depth})")


def queue_receive(name: str) -> None:
    validate_queue_name(name)
    context, namespace = get_kube_target()
    res_name = resource_name(name)

    result = exec_command(
        f"statefulset/{res_name}",
        ["sh", "-c", 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --raw LPOP "$QUEUE_KEY"'],
        namespace=namespace,
        context=context,
    )
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        raise typer.Exit(code=1)

    body = result.stdout.rstrip("\r\n")
    if not body:
        print(f"[RAIOS] Queue '{name}' is empty.")
        return

    print(body)


def queue_logs(name: str, *, tail: int = 100) -> None:
    validate_queue_name(name)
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


def queue_restart(name: str, *, wait: bool = True, timeout: str = "120s") -> None:
    validate_queue_name(name)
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

    print(f"[RAIOS] Queue restarted: {name}")


def queue_delete(name: str, *, delete_data: bool = False) -> None:
    validate_queue_name(name)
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
            f"raios.io/queue={name}",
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

        print(f"[RAIOS] Queue deleted with persistent data: {name}")
    else:
        print(
            f"[RAIOS] Queue compute removed: {name} "
            "(PVC and credentials preserved; pass --delete-data to remove data)"
        )
