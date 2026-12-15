from pathlib import Path
import re
import secrets
from typing import Optional
import typer
import yaml

from raioscli.control.region import get_kube_target
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    exec_command,
    get_secret_data,
    get_service_endpoint,
    run_kubectl,
    wait_for_statefulset_rollout,
)


MINIO_IMAGE = "pgsty/silo:latest"
MC_IMAGE = "pgsty/mc:latest"
STORE_RESOURCE_NAME = "raios-object-store"
STORE_SECRET_NAME = "raios-object-store-credentials"
S3_PORT = 9000
CONSOLE_PORT = 9001
ROOT_USER = "raiosadmin"

_BUCKET_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


def validate_bucket_name(bucket: str) -> str:
    if not bucket or not _BUCKET_PATTERN.match(bucket):
        print(
            "[RAIOS] Invalid bucket name. Use 3-63 lowercase letters, numbers, "
            "and hyphens (must start and end with alphanumeric), e.g. 'statements'."
        )
        raise typer.Exit(code=1)
    return bucket


def s3_endpoint_url(namespace: str) -> str:
    return f"http://{STORE_RESOURCE_NAME}.{namespace}.svc.cluster.local:{S3_PORT}"


def console_endpoint_url(namespace: str) -> str:
    return f"http://{STORE_RESOURCE_NAME}.{namespace}.svc.cluster.local:{CONSOLE_PORT}"


def build_minio_manifests(
    *,
    namespace: str,
    password: str,
    storage_size: str = "5Gi",
    include_secret: bool = True,
) -> str:
    """
    Build Kubernetes YAML manifests (Secret, ClusterIP Service, StatefulSet + PVC)
    for the RAIOS-managed MinIO S3-compatible object store with an `mc` CLI sidecar.
    """
    s3_url = s3_endpoint_url(namespace)
    console_url = console_endpoint_url(namespace)

    labels = {
        "app": STORE_RESOURCE_NAME,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "object-storage",
        "raios.io/engine": "minio",
    }

    docs: list[dict] = []

    if include_secret:
        docs.append(
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {
                    "name": STORE_SECRET_NAME,
                    "namespace": namespace,
                    "labels": labels,
                },
                "type": "Opaque",
                "stringData": {
                    "MINIO_ROOT_USER": ROOT_USER,
                    "MINIO_ROOT_PASSWORD": password,
                    "AWS_ACCESS_KEY_ID": ROOT_USER,
                    "AWS_SECRET_ACCESS_KEY": password,
                    "S3_ENDPOINT": s3_url,
                    "CONSOLE_ENDPOINT": console_url,
                },
            }
        )

    docs.append(
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": STORE_RESOURCE_NAME,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": {
                "type": "ClusterIP",
                "selector": {"app": STORE_RESOURCE_NAME},
                "ports": [
                    {
                        "name": "s3",
                        "port": S3_PORT,
                        "targetPort": "s3",
                    },
                    {
                        "name": "console",
                        "port": CONSOLE_PORT,
                        "targetPort": "console",
                    },
                ],
            },
        }
    )

    docs.append(
        {
            "apiVersion": "apps/v1",
            "kind": "StatefulSet",
            "metadata": {
                "name": STORE_RESOURCE_NAME,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": {
                "serviceName": STORE_RESOURCE_NAME,
                "replicas": 1,
                "selector": {"matchLabels": {"app": STORE_RESOURCE_NAME}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "name": "minio",
                                "image": MINIO_IMAGE,
                                "args": [
                                    "server",
                                    "/data",
                                    "--console-address",
                                    f":{CONSOLE_PORT}",
                                ],
                                "ports": [
                                    {"name": "s3", "containerPort": S3_PORT},
                                    {"name": "console", "containerPort": CONSOLE_PORT},
                                ],
                                "envFrom": [
                                    {"secretRef": {"name": STORE_SECRET_NAME}}
                                ],
                                "resources": {
                                    "requests": {"cpu": "100m", "memory": "128Mi"},
                                    "limits": {"cpu": "500m", "memory": "512Mi"},
                                },
                                "readinessProbe": {
                                    "httpGet": {
                                        "path": "/minio/health/ready",
                                        "port": "s3",
                                    },
                                    "initialDelaySeconds": 5,
                                    "periodSeconds": 5,
                                },
                                "livenessProbe": {
                                    "httpGet": {
                                        "path": "/minio/health/live",
                                        "port": "s3",
                                    },
                                    "initialDelaySeconds": 15,
                                    "periodSeconds": 10,
                                },
                                "volumeMounts": [
                                    {"name": "data", "mountPath": "/data"}
                                ],
                            },
                            {
                                "name": "mc",
                                "image": MC_IMAGE,
                                "command": ["sh", "-c", "while true; do sleep 3600; done"],
                                "envFrom": [
                                    {"secretRef": {"name": STORE_SECRET_NAME}}
                                ],
                                "resources": {
                                    "requests": {"cpu": "10m", "memory": "32Mi"},
                                    "limits": {"cpu": "100m", "memory": "128Mi"},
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
                                "requests": {"storage": storage_size}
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


def _run_mc(
    mc_args: list[str],
    *,
    namespace: str,
    context: str,
    input_text: Optional[str] = None,
):
    script = (
        'mc alias set local http://127.0.0.1:9000 '
        '"$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && '
        'exec mc "$@"'
    )
    return exec_command(
        f"statefulset/{STORE_RESOURCE_NAME}",
        ["sh", "-c", script, "raios-mc", *mc_args],
        namespace=namespace,
        context=context,
        container="mc",
        input_text=input_text,
    )


def ensure_object_store(
    *,
    namespace: str,
    context: str,
    storage_size: str = "5Gi",
    wait: bool = True,
    timeout: str = "180s",
) -> None:
    existing_secret = get_secret_data(
        STORE_SECRET_NAME,
        namespace=namespace,
        context=context,
    )
    if existing_secret and existing_secret.get("MINIO_ROOT_PASSWORD"):
        password = existing_secret["MINIO_ROOT_PASSWORD"]
        include_secret = False
    else:
        password = secrets.token_urlsafe(18)
        include_secret = True

    manifest_yaml = build_minio_manifests(
        namespace=namespace,
        password=password,
        storage_size=storage_size,
        include_secret=include_secret,
    )

    result = apply_manifest_yaml(manifest_yaml, namespace=namespace, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for object store (statefulset/{STORE_RESOURCE_NAME}) to become ready...")
        rollout = wait_for_statefulset_rollout(
            STORE_RESOURCE_NAME,
            namespace=namespace,
            context=context,
            timeout=timeout,
        )
        if not _print_result(rollout):
            raise typer.Exit(code=1)


def storage_create(
    bucket: str,
    *,
    size: str = "5Gi",
    wait: bool = True,
    timeout: str = "180s",
) -> None:
    validate_bucket_name(bucket)
    context, namespace = get_kube_target()

    # Always wait for MinIO object store readiness before executing `mc mb`.
    ensure_object_store(
        namespace=namespace,
        context=context,
        storage_size=size,
        wait=True,
        timeout=timeout,
    )

    res = _run_mc(["mb", "--ignore-existing", f"local/{bucket}"], namespace=namespace, context=context)
    if not _print_result(res):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Bucket ready: {bucket}")
    print(f"[RAIOS] S3 Endpoint : {s3_endpoint_url(namespace)}")
    print(f"[RAIOS] Credentials : run 'raios storage credentials'")


def storage_list() -> None:
    context, namespace = get_kube_target()
    res = _run_mc(["ls", "local"], namespace=namespace, context=context)
    if not _print_result(res):
        raise typer.Exit(code=1)


def storage_status(bucket: Optional[str] = None) -> None:
    context, namespace = get_kube_target()

    sts = run_kubectl(
        "get",
        "statefulset",
        STORE_RESOURCE_NAME,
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
        "raios.io/resource-type=object-storage",
        context=context,
    )
    if pvc.returncode == 0 and pvc.stdout.strip() and "No resources found" not in pvc.stdout:
        print()
        print("Persistent Storage:")
        print(pvc.stdout.strip())

    endpoint = get_service_endpoint(STORE_RESOURCE_NAME, namespace=namespace, context=context)
    if endpoint:
        print()
        print(f"Service  : {endpoint}")
    print(f"S3 URL   : {s3_endpoint_url(namespace)}")

    if bucket:
        validate_bucket_name(bucket)
        stat = _run_mc(["stat", f"local/{bucket}"], namespace=namespace, context=context)
        if stat.returncode == 0 and stat.stdout.strip():
            print()
            print(f"Bucket ({bucket}):")
            print(stat.stdout.strip())
        elif stat.returncode != 0:
            if stat.stderr:
                print(stat.stderr.strip())
            raise typer.Exit(code=1)


def storage_credentials() -> None:
    context, namespace = get_kube_target()
    data = get_secret_data(STORE_SECRET_NAME, namespace=namespace, context=context)
    if not data:
        print(
            f"[RAIOS] Object store credentials not found (secret/{STORE_SECRET_NAME}). "
            "Create a bucket first with 'raios storage create <bucket>'."
        )
        raise typer.Exit(code=1)

    print()
    print("RAIOS OBJECT STORAGE CREDENTIALS")
    print("-" * 52)
    print(f"S3 Endpoint        : {data.get('S3_ENDPOINT', s3_endpoint_url(namespace))}")
    print(f"Console Endpoint   : {data.get('CONSOLE_ENDPOINT', console_endpoint_url(namespace))}")
    print(f"AWS_ACCESS_KEY_ID  : {data.get('AWS_ACCESS_KEY_ID', ROOT_USER)}")
    print(f"AWS_SECRET_ACCESS  : {data.get('AWS_SECRET_ACCESS_KEY', '')}")
    print()


def storage_endpoint(bucket: Optional[str] = None) -> None:
    _, namespace = get_kube_target()
    url = s3_endpoint_url(namespace)
    print(f"S3 Endpoint : {url}")
    if bucket:
        validate_bucket_name(bucket)
        print(f"Bucket URI  : s3://{bucket}")


def storage_put(bucket: str, key: str, source: str) -> None:
    validate_bucket_name(bucket)
    context, namespace = get_kube_target()

    candidate = Path(source)
    payload = candidate.read_text(encoding="utf-8") if candidate.is_file() else source

    res = _run_mc(
        ["pipe", f"local/{bucket}/{key}"],
        namespace=namespace,
        context=context,
        input_text=payload,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Uploaded object: s3://{bucket}/{key}")


def storage_get(bucket: str, key: str, *, out: Optional[str] = None) -> None:
    validate_bucket_name(bucket)
    context, namespace = get_kube_target()

    res = _run_mc(["cat", f"local/{bucket}/{key}"], namespace=namespace, context=context)
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    if out:
        Path(out).write_text(res.stdout, encoding="utf-8")
        print(f"[RAIOS] Downloaded s3://{bucket}/{key} -> {out}")
    else:
        print(res.stdout, end="")


def storage_objects(bucket: str) -> None:
    validate_bucket_name(bucket)
    context, namespace = get_kube_target()

    res = _run_mc(["ls", f"local/{bucket}"], namespace=namespace, context=context)
    if not _print_result(res):
        raise typer.Exit(code=1)


def storage_rm(bucket: str, key: str) -> None:
    validate_bucket_name(bucket)
    context, namespace = get_kube_target()

    res = _run_mc(["rm", f"local/{bucket}/{key}"], namespace=namespace, context=context)
    if not _print_result(res):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Removed object: s3://{bucket}/{key}")


def storage_delete(bucket: str, *, force: bool = False) -> None:
    validate_bucket_name(bucket)
    context, namespace = get_kube_target()

    args = ["rb"]
    if force:
        args.append("--force")
    args.append(f"local/{bucket}")

    res = _run_mc(args, namespace=namespace, context=context)
    if not _print_result(res):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Deleted bucket: {bucket}")
