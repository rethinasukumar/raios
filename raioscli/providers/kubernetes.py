import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Optional


DEFAULT_CONTEXT = "docker-desktop"
DEFAULT_SYSTEM_NAMESPACE = "raios-system"
DEFAULT_WORKLOADS_NAMESPACE = "raios-workloads"
DEFAULT_NAMESPACE = DEFAULT_WORKLOADS_NAMESPACE

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKLOAD_DIR = PROJECT_ROOT / "kubernetes" / "workloads"


def hidden_subprocess_kwargs() -> dict:
    """
    Return Windows-specific subprocess kwargs that suppress flashing console /
    Windows Terminal windows for background CLI invocations.
    """
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        "startupinfo": si,
    }


def _run_command(
    command: list[str],
    *,
    input_text: Optional[str] = None,
    timeout: Optional[int] = None,
) -> subprocess.CompletedProcess[str]:
    try:
        kwargs: dict = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            **hidden_subprocess_kwargs(),
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        if input_text is not None:
            kwargs["input"] = input_text
        else:
            kwargs["stdin"] = subprocess.DEVNULL
        return subprocess.run(command, **kwargs)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=command,
            returncode=124,
            stdout="",
            stderr=f"Command timed out after {timeout}s: {' '.join(command)}",
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(
            args=command,
            returncode=127,
            stdout="",
            stderr=f"Command not found: {command[0]}",
        )


def run_docker(*arguments: str) -> subprocess.CompletedProcess[str]:
    return _run_command(["docker", *arguments])


def run_kubectl(
    *arguments: str,
    context: Optional[str] = None,
    input_text: Optional[str] = None,
    timeout: Optional[int] = None,
) -> subprocess.CompletedProcess[str]:
    cmd = ["kubectl"]
    if context:
        cmd.extend(["--context", context])
    cmd.extend(arguments)
    if timeout is not None:
        return _run_command(cmd, input_text=input_text, timeout=timeout)
    return _run_command(cmd, input_text=input_text)


# --------------------------------------------------
# Docker Desktop / Docker VMM Health
# --------------------------------------------------


def docker_cli_installed() -> bool:
    return shutil.which("docker") is not None


def kubectl_cli_installed() -> bool:
    return shutil.which("kubectl") is not None


def docker_available() -> bool:
    result = run_docker("info", "--format", "{{.ServerVersion}}")
    return result.returncode == 0 and bool(result.stdout.strip())


def docker_runtime_info() -> dict[str, str]:
    """
    Query Docker Desktop engine metadata (version, OS, runtime info).
    """
    result = run_docker(
        "info",
        "--format",
        "{{.ServerVersion}}|{{.OperatingSystem}}|{{.OSType}}|{{.Name}}",
    )
    if result.returncode != 0 or not result.stdout.strip():
        return {}

    parts = result.stdout.strip().split("|")
    if len(parts) < 4:
        return {}

    return {
        "server_version": parts[0],
        "operating_system": parts[1],
        "os_type": parts[2],
        "name": parts[3],
    }


# --------------------------------------------------
# Kubernetes Cluster, Version & StorageClass Discovery
# --------------------------------------------------


def current_context() -> Optional[str]:
    result = run_kubectl("config", "current-context")
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def context_exists(context: str = DEFAULT_CONTEXT) -> bool:
    result = run_kubectl("config", "get-contexts", "-o", "name")
    if result.returncode != 0:
        return False
    contexts = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return context in contexts


def is_available(context: Optional[str] = DEFAULT_CONTEXT) -> bool:
    result = run_kubectl(
        "get",
        "nodes",
        "--no-headers",
        context=context,
    )
    return result.returncode == 0


def kubernetes_version(context: Optional[str] = DEFAULT_CONTEXT) -> Optional[str]:
    """
    Return the Kubernetes server gitVersion (e.g. v1.30.2) if reachable.
    """
    result = run_kubectl("version", "-o", "json", context=context)
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        payload = json.loads(result.stdout)
        return payload.get("serverVersion", {}).get("gitVersion")
    except json.JSONDecodeError:
        return None


def default_storage_class(context: Optional[str] = DEFAULT_CONTEXT) -> Optional[str]:
    """
    Discover the default Kubernetes StorageClass name, if one is configured.
    """
    result = run_kubectl("get", "storageclass", "-o", "json", context=context)
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        items = json.loads(result.stdout).get("items", [])
    except json.JSONDecodeError:
        return None

    for item in items:
        annotations = item.get("metadata", {}).get("annotations") or {}
        if (
            annotations.get("storageclass.kubernetes.io/is-default-class") == "true"
            or annotations.get("storageclass.beta.kubernetes.io/is-default-class") == "true"
        ):
            return item.get("metadata", {}).get("name")
    return None


# --------------------------------------------------
# Namespace & Safe Region Cleanup
# --------------------------------------------------


def namespace_exists(
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> bool:
    result = run_kubectl("get", "namespace", namespace, context=context)
    return result.returncode == 0


def ensure_namespace(
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    if namespace_exists(namespace=namespace, context=context):
        return subprocess.CompletedProcess(
            args=["kubectl", "get", "namespace", namespace],
            returncode=0,
            stdout=f"namespace/{namespace} unchanged",
            stderr="",
        )

    create_result = run_kubectl(
        "create",
        "namespace",
        namespace,
        context=context,
    )
    if create_result.returncode != 0:
        return create_result

    run_kubectl(
        "label",
        "namespace",
        namespace,
        "app.kubernetes.io/managed-by=raios",
        "--overwrite",
        context=context,
    )
    return create_result


def cleanup_managed_resources(
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    """
    Remove RAIOS-managed compute/service resources while preserving PVCs and data.
    """
    return run_kubectl(
        "delete",
        "deployments,statefulsets,services,jobs,cronjobs",
        "-n",
        namespace,
        "-l",
        "app.kubernetes.io/managed-by=raios",
        "--ignore-not-found=true",
        context=context,
    )


def delete_namespace(
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "delete",
        "namespace",
        namespace,
        "--ignore-not-found=true",
        context=context,
    )


# --------------------------------------------------
# Node Queries
# --------------------------------------------------


def list_nodes(
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl("get", "nodes", "-o", "wide", context=context)


def describe_node(
    name: str,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl("describe", "node", name, context=context)


def get_node_status(
    name: Optional[str] = None,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    if name:
        return run_kubectl("get", "node", name, "-o", "wide", context=context)
    return run_kubectl("get", "nodes", "-o", "wide", context=context)


# --------------------------------------------------
# Workload / Application Operations (Phase 3A)
# --------------------------------------------------


def resolve_manifest(filename: str) -> Path:
    pkg_bundles = Path(__file__).resolve().parents[1] / "bundles"
    candidates = [
        Path("kubernetes") / "workloads" / filename,
        WORKLOAD_DIR / filename,
        pkg_bundles / filename,
    ]
    for path in candidates:
        if path.exists():
            return path

    raise FileNotFoundError(
        f"Manifest not found: {filename} (searched {', '.join(str(p) for p in candidates)})"
    )


def deploy_manifest(
    filename: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    manifest = resolve_manifest(filename)

    ns_result = ensure_namespace(namespace=namespace, context=context)
    if ns_result.returncode != 0:
        return ns_result

    return run_kubectl(
        "apply",
        "-n",
        namespace,
        "-f",
        str(manifest),
        context=context,
    )


def delete_manifest(
    filename: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    manifest = resolve_manifest(filename)

    return run_kubectl(
        "delete",
        "-n",
        namespace,
        "-f",
        str(manifest),
        "--ignore-not-found=true",
        context=context,
    )


def wait_for_rollout(
    name: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
    timeout: str = "120s",
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "rollout",
        "status",
        f"deployment/{name}",
        "-n",
        namespace,
        f"--timeout={timeout}",
        context=context,
    )


def workload_logs(
    name: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
    tail: int = 100,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "logs",
        f"deployment/{name}",
        "-n",
        namespace,
        f"--tail={tail}",
        context=context,
    )


def restart_workload(
    name: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "rollout",
        "restart",
        f"deployment/{name}",
        "-n",
        namespace,
        context=context,
    )


def scale_workload(
    name: str,
    replicas: int,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "scale",
        f"deployment/{name}",
        f"--replicas={replicas}",
        "-n",
        namespace,
        context=context,
    )


def get_service_endpoint(
    name: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> Optional[str]:
    """
    Return a human-readable Kubernetes Service DNS endpoint if the Service exists.
    """
    result = run_kubectl("get", "service", name, "-n", namespace, "-o", "json", context=context)
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        svc = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None

    spec = svc.get("spec") or {}
    ports = spec.get("ports") or []
    port_str = ",".join(str(p.get("port")) for p in ports if p.get("port"))
    cluster_ip = spec.get("clusterIP", "None")
    dns = f"{name}.{namespace}.svc.cluster.local"
    if port_str:
        return f"{dns}:{port_str} (ClusterIP {cluster_ip})"
    return f"{dns} (ClusterIP {cluster_ip})"


def list_workloads(
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "get",
        "deployments",
        "-n",
        namespace,
        "-o",
        "wide",
        context=context,
    )


def workload_status(
    name: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "get",
        "deployment",
        name,
        "-n",
        namespace,
        "-o",
        "wide",
        context=context,
    )


# --------------------------------------------------
# Stateful Services / Secrets / Interactive Exec (Phase 5)
# --------------------------------------------------


def apply_manifest_yaml(
    manifest_yaml: str,
    namespace: Optional[str] = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    if namespace:
        ns_result = ensure_namespace(namespace=namespace, context=context)
        if ns_result.returncode != 0:
            return ns_result
        return run_kubectl(
            "apply",
            "-n",
            namespace,
            "-f",
            "-",
            context=context,
            input_text=manifest_yaml,
        )

    return run_kubectl(
        "apply",
        "-f",
        "-",
        context=context,
        input_text=manifest_yaml,
    )


def get_secret_data(
    secret_name: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> Optional[dict[str, str]]:
    """
    Fetch and base64-decode a Kubernetes Secret's `.data` map.
    Returns None if the Secret does not exist.
    """
    result = run_kubectl(
        "get",
        "secret",
        secret_name,
        "-n",
        namespace,
        "-o",
        "json",
        context=context,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        raw_data = json.loads(result.stdout).get("data") or {}
    except json.JSONDecodeError:
        return None

    decoded: dict[str, str] = {}
    for key, b64_val in raw_data.items():
        try:
            decoded[key] = base64.b64decode(b64_val).decode("utf-8")
        except Exception:
            decoded[key] = ""
    return decoded


def wait_for_statefulset_rollout(
    name: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
    timeout: str = "180s",
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "rollout",
        "status",
        f"statefulset/{name}",
        "-n",
        namespace,
        f"--timeout={timeout}",
        context=context,
    )


def statefulset_logs(
    name: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
    tail: int = 100,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "logs",
        f"statefulset/{name}",
        "-n",
        namespace,
        f"--tail={tail}",
        context=context,
    )


def restart_statefulset(
    name: str,
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> subprocess.CompletedProcess[str]:
    return run_kubectl(
        "rollout",
        "restart",
        f"statefulset/{name}",
        "-n",
        namespace,
        context=context,
    )


def exec_command(
    target: str,
    command: list[str],
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
    *,
    container: Optional[str] = None,
    input_text: Optional[str] = None,
) -> subprocess.CompletedProcess[str]:
    """
    Run a non-interactive command inside a Kubernetes pod/statefulset/deployment.
    """
    args = ["exec"]
    if input_text is not None:
        args.append("-i")
    args.extend(["-n", namespace, target])
    if container:
        args.extend(["-c", container])
    args.extend(["--", *command])
    return run_kubectl(*args, context=context, input_text=input_text)


def exec_interactive(
    target: str,
    command: list[str],
    namespace: str = DEFAULT_WORKLOADS_NAMESPACE,
    context: Optional[str] = DEFAULT_CONTEXT,
) -> int:
    """
    Run an interactive kubectl exec session attached to the user's terminal.
    """
    cmd = ["kubectl"]
    if context:
        cmd.extend(["--context", context])
    cmd.extend(["exec", "-it", "-n", namespace, target, "--", *command])
    try:
        result = subprocess.run(cmd)
        return result.returncode
    except FileNotFoundError:
        print("[RAIOS] Command not found: kubectl")
        return 127
