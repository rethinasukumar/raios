import socket
import subprocess
import time
from typing import Optional
import typer
import yaml

from raioscli.control.region import get_kube_namespaces
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    ensure_namespace,
    get_service_endpoint,
    run_kubectl,
    wait_for_rollout,
)


FLOCI_VERSION = "latest"
FLOCI_IMAGE = f"floci/floci:{FLOCI_VERSION}"
AWSCLI_IMAGE = "amazon/aws-cli:2.22.0"
FLOCI_RESOURCE_NAME = "raios-floci"
FLOCI_SECRET_NAME = "raios-floci-credentials"
FLOCI_PVC_NAME = "raios-floci-data"
FLOCI_PORT = 4566
LOCAL_AWS_ACCESS_KEY = "test"
LOCAL_AWS_SECRET_KEY = "test"
LOCAL_AWS_REGION = "us-east-1"

COMPATIBILITY_MATRIX: list[tuple[str, str, str]] = [
    ("Lambda", "create/update/list/get/invoke/delete", "Kubernetes pod executor"),
    ("DynamoDB", "create/list/put/get/delete tables", "Persistent via Floci PVC"),
    ("Secrets Manager", "create/put/get/delete secrets", "Auto-synced with raios db"),
    ("RDS (PostgreSQL)", "create/describe/delete DB instances", "Requires --with-docker"),
    ("S3", "bucket & object CRUD", "Supported via Floci / MinIO"),
    ("SQS", "queue create/send/receive/delete", "Supported via Floci"),
    ("STS", "GetCallerIdentity", "Local credential verification"),
    ("CloudWatch Logs", "log groups & streams for Lambda", "Function logs"),
]


def floci_endpoint_url(system_namespace: str) -> str:
    return f"http://{FLOCI_RESOURCE_NAME}.{system_namespace}.svc.cluster.local:{FLOCI_PORT}"


def build_floci_manifests(
    *,
    system_namespace: str,
    workloads_namespace: str = "raios-workloads",
    image: str = FLOCI_IMAGE,
    storage_size: str = "1Gi",
    with_docker: bool = False,
) -> str:
    """
    Build Kubernetes YAML manifests (ServiceAccount, RBAC Role/RoleBinding, PVC,
    Secret, ClusterIP Service, Deployment) for the persistent Floci AWS compatibility
    gateway with the native Kubernetes Lambda pod executor + aws-cli sidecar.
    """
    endpoint = floci_endpoint_url(system_namespace)
    labels = {
        "app": FLOCI_RESOURCE_NAME,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "aws-compatibility",
        "raios.io/engine": "floci",
        "raios.io/floci-version": FLOCI_VERSION,
    }

    floci_mounts = [
        {"name": "floci-data", "mountPath": "/app/data"},
    ]
    pod_volumes: list[dict] = [
        {
            "name": "floci-data",
            "persistentVolumeClaim": {"claimName": FLOCI_PVC_NAME},
        }
    ]

    if with_docker:
        floci_mounts.append({"name": "docker-sock", "mountPath": "/var/run/docker.sock"})
        pod_volumes.append(
            {
                "name": "docker-sock",
                "hostPath": {
                    "path": "/var/run/docker.sock",
                    "type": "Socket",
                },
            }
        )

    docs = [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {
                "name": FLOCI_RESOURCE_NAME,
                "namespace": system_namespace,
                "labels": labels,
            },
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {
                "name": f"{FLOCI_RESOURCE_NAME}-lambda-executor",
                "namespace": workloads_namespace,
                "labels": labels,
            },
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["pods", "pods/log"],
                    "verbs": ["get", "list", "watch", "create", "delete"],
                }
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {
                "name": f"{FLOCI_RESOURCE_NAME}-lambda-executor",
                "namespace": workloads_namespace,
                "labels": labels,
            },
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": FLOCI_RESOURCE_NAME,
                    "namespace": system_namespace,
                }
            ],
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": f"{FLOCI_RESOURCE_NAME}-lambda-executor",
            },
        },
        {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {
                "name": FLOCI_PVC_NAME,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "accessModes": ["ReadWriteOnce"],
                "resources": {
                    "requests": {"storage": storage_size},
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": FLOCI_SECRET_NAME,
                "namespace": system_namespace,
                "labels": labels,
            },
            "type": "Opaque",
            "stringData": {
                "AWS_ACCESS_KEY_ID": LOCAL_AWS_ACCESS_KEY,
                "AWS_SECRET_ACCESS_KEY": LOCAL_AWS_SECRET_KEY,
                "AWS_DEFAULT_REGION": LOCAL_AWS_REGION,
                "AWS_ENDPOINT_URL": endpoint,
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": FLOCI_RESOURCE_NAME,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "type": "ClusterIP",
                "selector": {"app": FLOCI_RESOURCE_NAME},
                "ports": [
                    {
                        "name": "aws-gateway",
                        "port": FLOCI_PORT,
                        "targetPort": "aws-gateway",
                    }
                ],
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "name": FLOCI_RESOURCE_NAME,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "selector": {"matchLabels": {"app": FLOCI_RESOURCE_NAME}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "serviceAccountName": FLOCI_RESOURCE_NAME,
                        "containers": [
                            {
                                "name": "floci",
                                "image": image,
                                "ports": [
                                    {
                                        "name": "aws-gateway",
                                        "containerPort": FLOCI_PORT,
                                    }
                                ],
                                "env": [
                                    {"name": "PORT", "value": str(FLOCI_PORT)},
                                    {"name": "FLOCI_STORAGE_MODE", "value": "hybrid"},
                                    {"name": "FLOCI_STORAGE_PERSISTENT_PATH", "value": "/app/data"},
                                    {"name": "FLOCI_SERVICES_LAMBDA_EXECUTOR", "value": "kubernetes"},
                                    {
                                        "name": "FLOCI_SERVICES_LAMBDA_KUBERNETES_NAMESPACE",
                                        "value": workloads_namespace,
                                    },
                                    {
                                        "name": "FLOCI_SERVICES_LAMBDA_KUBERNETES_LABELS",
                                        "value": "app.kubernetes.io/managed-by=raios,raios.io/resource-type=function",
                                    },
                                ],
                                "resources": {
                                    "requests": {"cpu": "100m", "memory": "128Mi"},
                                    "limits": {"cpu": "500m", "memory": "512Mi"},
                                },
                                "readinessProbe": {
                                    "tcpSocket": {"port": "aws-gateway"},
                                    "initialDelaySeconds": 5,
                                    "periodSeconds": 10,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "livenessProbe": {
                                    "tcpSocket": {"port": "aws-gateway"},
                                    "initialDelaySeconds": 15,
                                    "periodSeconds": 10,
                                },
                                "volumeMounts": floci_mounts,
                            },
                            {
                                "name": "awscli",
                                "image": AWSCLI_IMAGE,
                                "command": ["sh", "-c", "while true; do sleep 3600; done"],
                                "envFrom": [
                                    {"secretRef": {"name": FLOCI_SECRET_NAME}}
                                ],
                                "resources": {
                                    "requests": {"cpu": "10m", "memory": "32Mi"},
                                    "limits": {"cpu": "150m", "memory": "192Mi"},
                                },
                            },
                        ],
                        "volumes": pod_volumes,
                    },
                },
            },
        },
    ]

    return yaml.safe_dump_all(docs, sort_keys=False)


def _print_result(result) -> bool:
    if result.stdout:
        print(result.stdout.strip())
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        return False
    return True


def aws_enable(
    *,
    image: str = FLOCI_IMAGE,
    storage_size: str = "1Gi",
    with_docker: bool = False,
    wait: bool = True,
    timeout: str = "180s",
) -> None:
    context, system_ns, workloads_ns = get_kube_namespaces()
    ensure_namespace(namespace=system_ns, context=context)
    ensure_namespace(namespace=workloads_ns, context=context)
    manifest = build_floci_manifests(
        system_namespace=system_ns,
        workloads_namespace=workloads_ns,
        image=image,
        storage_size=storage_size,
        with_docker=with_docker,
    )

    result = apply_manifest_yaml(manifest, namespace=None, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for Floci AWS gateway (deployment/{FLOCI_RESOURCE_NAME})...")
        rollout = wait_for_rollout(
            FLOCI_RESOURCE_NAME,
            namespace=system_ns,
            context=context,
            timeout=timeout,
        )
        if not _print_result(rollout):
            raise typer.Exit(code=1)

    print()
    print("RAIOS AWS COMPATIBILITY ENABLED (Floci)")
    print("-" * 56)
    print(f"Floci Image        : {image}")
    print(f"Persistence        : hybrid PVC ({FLOCI_PVC_NAME}, {storage_size})")
    print(f"Docker RDS Mode    : {'Enabled (/var/run/docker.sock)' if with_docker else 'Disabled (pass --with-docker for aws rds)'}")
    print(f"Namespace          : {system_ns}")
    print(f"Cluster Endpoint   : {floci_endpoint_url(system_ns)}")
    print(f"Local Credentials  : AWS_ACCESS_KEY_ID={LOCAL_AWS_ACCESS_KEY} / AWS_SECRET_ACCESS_KEY={LOCAL_AWS_SECRET_KEY}")
    print(f"Default Region     : {LOCAL_AWS_REGION}")
    print(
        f"Host Port-Forward  : kubectl -n {system_ns} port-forward "
        f"svc/{FLOCI_RESOURCE_NAME} {FLOCI_PORT}:{FLOCI_PORT}"
    )
    print()


def aws_status() -> None:
    context, system_ns, _ = get_kube_namespaces()
    res = run_kubectl(
        "get",
        "deployment",
        FLOCI_RESOURCE_NAME,
        "-n",
        system_ns,
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    svc = get_service_endpoint(FLOCI_RESOURCE_NAME, namespace=system_ns, context=context)
    print()
    print(f"Floci Version : {FLOCI_VERSION} ({FLOCI_IMAGE})")
    print(f"Endpoint      : {floci_endpoint_url(system_ns)}")
    if svc:
        print(f"Service       : {svc}")


def aws_endpoint() -> None:
    _, system_ns, _ = get_kube_namespaces()
    print(f"Cluster Endpoint  : {floci_endpoint_url(system_ns)}")
    print(f"Host Local URL    : http://localhost:{FLOCI_PORT}")
    print(
        f"Port-Forward Cmd  : kubectl -n {system_ns} port-forward "
        f"svc/{FLOCI_RESOURCE_NAME} {FLOCI_PORT}:{FLOCI_PORT}"
    )


def aws_services() -> None:
    print()
    print(f"RAIOS AWS COMPATIBILITY MATRIX (Floci {FLOCI_VERSION})")
    print("-" * 76)
    print(f"{'Service':<20}{'Supported Scope':<36}{'Notes'}")
    print("-" * 76)
    for service, scope, notes in COMPATIBILITY_MATRIX:
        print(f"{service:<20}{scope:<36}{notes}")
    print()
    print("Note: Only operations explicitly listed and tested are supported (no full AWS parity claim).")
    print()


def aws_disable(*, delete_data: bool = False) -> None:
    context, system_ns, workloads_ns = get_kube_namespaces()
    kinds = "deployment,service,secret,serviceaccount,pvc" if delete_data else "deployment,service,secret,serviceaccount"
    res = run_kubectl(
        "delete",
        kinds,
        "-n",
        system_ns,
        "-l",
        "raios.io/resource-type=aws-compatibility",
        "--ignore-not-found=true",
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    run_kubectl(
        "delete",
        "role,rolebinding",
        "-n",
        workloads_ns,
        "-l",
        "raios.io/resource-type=aws-compatibility",
        "--ignore-not-found=true",
        context=context,
    )

    if delete_data:
        print("[RAIOS] Floci AWS compatibility disabled and persistent PVC deleted.")
    else:
        print("[RAIOS] Floci AWS compatibility disabled (PVC preserved; pass --delete-data to wipe).")


def start_floci_port_forward(
    local_port: int = 4567,
    *,
    wait_seconds: float = 6.0,
) -> Optional[subprocess.Popen]:
    """
    Start a background `kubectl port-forward` to svc/raios-floci on `local_port`.
    Returns the Popen handle if started, or None if Floci is not deployed.
    """
    context, system_ns, _ = get_kube_namespaces()
    check = run_kubectl(
        "get",
        "service",
        FLOCI_RESOURCE_NAME,
        "-n",
        system_ns,
        context=context,
    )
    if check.returncode != 0:
        print(
            f"[RAIOS] Note: svc/{FLOCI_RESOURCE_NAME} not found in '{system_ns}'. "
            "RDS interception is active; run 'raios aws enable' for Floci pass-through."
        )
        return None

    cmd = ["kubectl"]
    if context:
        cmd.extend(["--context", context])
    cmd.extend(
        [
            "-n",
            system_ns,
            "port-forward",
            f"svc/{FLOCI_RESOURCE_NAME}",
            f"{local_port}:{FLOCI_PORT}",
        ]
    )

    from raioscli.providers.kubernetes import hidden_subprocess_kwargs

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            **hidden_subprocess_kwargs(),
        )
    except FileNotFoundError:
        print("[RAIOS] Warning: kubectl not found; skipping automatic Floci port-forward.")
        return None

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            err = (proc.stderr.read() if proc.stderr else "").strip()
            print(f"[RAIOS] Warning: Floci port-forward exited early: {err}")
            return None
        try:
            with socket.create_connection(("127.0.0.1", local_port), timeout=0.25):
                print(
                    f"[RAIOS] Floci port-forward   : 127.0.0.1:{local_port} -> "
                    f"{system_ns}/svc/{FLOCI_RESOURCE_NAME}:{FLOCI_PORT}"
                )
                return proc
        except OSError:
            time.sleep(0.2)

    print(
        f"[RAIOS] Warning: Floci port-forward started (pid={proc.pid}) "
        f"but 127.0.0.1:{local_port} is still initializing."
    )
    return proc


def stop_floci_port_forward(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
