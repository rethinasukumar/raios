import re
from typing import Optional
import typer
import yaml

from raioscli.control.region import get_kube_target
from raioscli.control.showcase_bundles import (
    PLANT_DNA_NAME,
    SHOWCASE_SPECS,
    SPACE_LAB_NAME,
    delete_showcase_bundle,
    deploy_showcase_bundle,
)
from raioscli.control.synthetic_bank import (
    BUNDLE_APP_NAME as SYNTHETIC_BANK_NAME,
    delete_synthetic_bank,
    deploy_synthetic_bank,
)
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    delete_manifest,
    deploy_manifest,
    exec_interactive,
    get_service_endpoint,
    list_workloads,
    restart_workload,
    run_kubectl,
    scale_workload,
    wait_for_rollout,
    workload_logs,
    workload_status,
)


APP_CATALOG: dict[str, dict[str, str]] = {
    "hello": {
        "manifest": "hello.yaml",
        "deployment": "hello-raios",
    },
    SYNTHETIC_BANK_NAME: {
        "bundle": "synthetic-bank",
        "deployment": SYNTHETIC_BANK_NAME,
    },
    PLANT_DNA_NAME: {
        "bundle": PLANT_DNA_NAME,
        "deployment": PLANT_DNA_NAME,
    },
    SPACE_LAB_NAME: {
        "bundle": SPACE_LAB_NAME,
        "deployment": SPACE_LAB_NAME,
    },
}

_APP_NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_app_name(name: str) -> str:
    if not name or len(name) > 50 or not _APP_NAME_PATTERN.match(name):
        print(
            "[RAIOS] Invalid application name. Use lowercase letters, numbers, "
            "and hyphens (max 50 chars), e.g. 'my-api'."
        )
        raise typer.Exit(code=1)
    return name


def _parse_env_list(env_items: Optional[list[str]]) -> list[dict[str, str]]:
    parsed: list[dict[str, str]] = []
    for item in env_items or []:
        if "=" not in item:
            print(f"[RAIOS] Invalid --env '{item}'. Expected KEY=VALUE.")
            raise typer.Exit(code=1)
        key, value = item.split("=", 1)
        parsed.append({"name": key, "value": value})
    return parsed


def build_custom_app_manifests(
    name: str,
    *,
    namespace: str,
    image: str,
    port: int = 80,
    replicas: int = 1,
    env: Optional[list[dict[str, str]]] = None,
) -> str:
    """
    Build Kubernetes YAML manifests (Deployment + ClusterIP Service) for any
    user-supplied container image (ECS / Cloud Run / Container Apps equivalent).
    """
    labels = {
        "app": name,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "application",
        "raios.io/app": name,
    }

    container: dict = {
        "name": name,
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"name": "http", "containerPort": port}],
        "resources": {
            "requests": {"cpu": "50m", "memory": "64Mi"},
            "limits": {"cpu": "500m", "memory": "512Mi"},
        },
    }
    if env:
        container["env"] = env

    docs = [
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "name": name,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": {
                "replicas": replicas,
                "selector": {"matchLabels": {"app": name}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {"containers": [container]},
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": name,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": {
                "type": "ClusterIP",
                "selector": {"app": name},
                "ports": [{"name": "http", "port": port, "targetPort": "http"}],
            },
        },
    ]
    return yaml.safe_dump_all(docs, sort_keys=False)


def _resolve_catalog_entry(name: str) -> tuple[str, dict[str, str]] | None:
    if name in APP_CATALOG:
        return name, APP_CATALOG[name]
    for app_name, entry in APP_CATALOG.items():
        if entry.get("deployment") == name:
            return app_name, entry
    return None


def _resolve_deployment_name(name: str) -> str:
    resolved = _resolve_catalog_entry(name)
    return resolved[1]["deployment"] if resolved else name


def print_result(result) -> bool:
    if result.stdout:
        print(result.stdout.strip())

    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        return False

    return True


def _resolve_target_namespace(default_ns: str, namespace: Optional[str]) -> str:
    if not namespace or not namespace.strip():
        return default_ns
    clean = namespace.strip().lower()
    if clean in ("workloads", "raios-workloads"):
        return default_ns
    return clean if clean.startswith("raios-") else f"raios-{clean}"


def app_deploy(
    name: str,
    *,
    image: Optional[str] = None,
    port: int = 80,
    replicas: int = 1,
    env: Optional[list[str]] = None,
    namespace: Optional[str] = None,
    wait: bool = True,
    timeout: str = "120s",
) -> None:
    if image:
        validate_app_name(name)
        env_list = _parse_env_list(env)
        context, default_ns = get_kube_target()
        target_ns = _resolve_target_namespace(default_ns, namespace)
        manifest_yaml = build_custom_app_manifests(
            name,
            namespace=target_ns,
            image=image,
            port=port,
            replicas=replicas,
            env=env_list,
        )
        result = apply_manifest_yaml(manifest_yaml, namespace=target_ns, context=context)
        if not print_result(result):
            raise typer.Exit(code=1)

        if wait:
            print(f"[RAIOS] Waiting for rollout of deployment/{name} in {target_ns}...")
            rollout = wait_for_rollout(name, namespace=target_ns, context=context, timeout=timeout)
            if not print_result(rollout):
                raise typer.Exit(code=1)

        endpoint = get_service_endpoint(name, namespace=target_ns, context=context)
        print(f"[RAIOS] Container app deployed: {name} (image={image}, port={port} in {target_ns})")
        if endpoint:
            print(f"[RAIOS] Service endpoint      : {endpoint}")
        return

    if name == SYNTHETIC_BANK_NAME:
        deploy_synthetic_bank(wait=wait, timeout=timeout)
        return

    if name in SHOWCASE_SPECS:
        _, default_ns = get_kube_target()
        target_ns = _resolve_target_namespace(default_ns, namespace)
        deploy_showcase_bundle(name, namespace=target_ns, wait=wait, timeout=timeout)
        return

    entry = APP_CATALOG.get(name)

    if not entry:
        known = ", ".join(sorted(APP_CATALOG))
        print(
            f"[RAIOS] Unknown application: {name} (catalog: {known}; "
            "or pass --image <image:tag> to deploy any container)."
        )
        raise typer.Exit(code=1)

    context, default_ns = get_kube_target()
    target_ns = _resolve_target_namespace(default_ns, namespace)
    deployment_name = entry["deployment"]

    try:
        result = deploy_manifest(
            entry["manifest"],
            namespace=target_ns,
            context=context,
        )
    except FileNotFoundError as exc:
        print(f"[RAIOS] {exc}")
        raise typer.Exit(code=1)

    if not print_result(result):
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for rollout of deployment/{deployment_name} in {target_ns}...")
        rollout = wait_for_rollout(
            deployment_name,
            namespace=target_ns,
            context=context,
            timeout=timeout,
        )
        if not print_result(rollout):
            raise typer.Exit(code=1)

    endpoint = get_service_endpoint(
        deployment_name,
        namespace=target_ns,
        context=context,
    )

    print(f"[RAIOS] Application deployed: {name} (deployment/{deployment_name} in {target_ns})")
    if endpoint:
        print(f"[RAIOS] Service endpoint   : {endpoint}")


def app_list() -> None:
    context, namespace = get_kube_target()
    result = list_workloads(namespace=namespace, context=context)
    if not print_result(result):
        raise typer.Exit(code=1)


def app_status(name: str) -> None:
    context, namespace = get_kube_target()
    deployment_name = _resolve_deployment_name(name)

    result = workload_status(
        deployment_name,
        namespace=namespace,
        context=context,
    )
    if not print_result(result):
        raise typer.Exit(code=1)

    endpoint = get_service_endpoint(
        deployment_name,
        namespace=namespace,
        context=context,
    )
    if endpoint:
        print(f"Endpoint: {endpoint}")


def app_logs(name: str, *, tail: int = 100) -> None:
    context, namespace = get_kube_target()
    deployment_name = _resolve_deployment_name(name)

    result = workload_logs(
        deployment_name,
        namespace=namespace,
        context=context,
        tail=tail,
    )
    if not print_result(result):
        raise typer.Exit(code=1)


def app_shell(name: str, *, cmd: Optional[str] = None, as_root: bool = False) -> None:
    """
    Open an interactive shell inside a deployed application container.
    Defaults to non-root `raios-user` (Zero-Trust); pass `as_root=True` for break-glass.
    """
    context, namespace = get_kube_target()
    deployment_name = _resolve_deployment_name(name)

    if cmd:
        shell_cmd = cmd
        print(f"[RAIOS] Running command in deployment/{deployment_name} ({namespace})...")
    elif as_root:
        shell_cmd = "command -v bash >/dev/null 2>&1 && exec bash || exec sh"
        print(f"[RAIOS] Opening shell in deployment/{deployment_name} as root (break-glass)...")
    else:
        shell_cmd = (
            "if ! id raios-user >/dev/null 2>&1; then "
            "  (useradd -m -s /bin/bash raios-user 2>/dev/null || adduser -D -s /bin/sh raios-user 2>/dev/null || true); "
            "fi; "
            "if id raios-user >/dev/null 2>&1; then "
            "  if command -v bash >/dev/null 2>&1; then exec su -s /bin/bash raios-user; "
            "  else exec su -s /bin/sh raios-user; fi; "
            "else "
            "  command -v bash >/dev/null 2>&1 && exec bash || exec sh; "
            "fi"
        )
        print(f"[RAIOS] Opening shell in deployment/{deployment_name} as raios-user (Zero-Trust non-root)...")

    code = exec_interactive(
        f"deployment/{deployment_name}",
        ["sh", "-c", shell_cmd],
        namespace=namespace,
        context=context,
    )
    if code != 0:
        raise typer.Exit(code=code)


def app_restart(name: str, *, wait: bool = True, timeout: str = "120s") -> None:
    context, namespace = get_kube_target()
    deployment_name = _resolve_deployment_name(name)

    result = restart_workload(
        deployment_name,
        namespace=namespace,
        context=context,
    )
    if not print_result(result):
        raise typer.Exit(code=1)

    if wait:
        rollout = wait_for_rollout(
            deployment_name,
            namespace=namespace,
            context=context,
            timeout=timeout,
        )
        if not print_result(rollout):
            raise typer.Exit(code=1)

    print(f"[RAIOS] Application restarted: {name}")


def app_scale(name: str, replicas: int) -> None:
    if replicas < 0:
        print("[RAIOS] Replicas must be >= 0")
        raise typer.Exit(code=1)

    context, namespace = get_kube_target()
    deployment_name = _resolve_deployment_name(name)

    result = scale_workload(
        deployment_name,
        replicas=replicas,
        namespace=namespace,
        context=context,
    )
    if not print_result(result):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Application scaled: {name} -> {replicas} replica(s)")


def app_delete(name: str, *, namespace: Optional[str] = None) -> None:
    if name == SYNTHETIC_BANK_NAME:
        delete_synthetic_bank()
        return

    if name in SHOWCASE_SPECS:
        _, default_ns = get_kube_target()
        target_ns = _resolve_target_namespace(default_ns, namespace)
        delete_showcase_bundle(name, namespace=target_ns)
        return

    resolved = _resolve_catalog_entry(name)
    if resolved:
        app_name, entry = resolved
        if app_name == SYNTHETIC_BANK_NAME:
            delete_synthetic_bank()
            return

        context, default_ns = get_kube_target()
        target_ns = _resolve_target_namespace(default_ns, namespace)
        try:
            result = delete_manifest(
                entry["manifest"],
                namespace=target_ns,
                context=context,
            )
        except FileNotFoundError as exc:
            print(f"[RAIOS] {exc}")
            raise typer.Exit(code=1)

        if not print_result(result):
            raise typer.Exit(code=1)

        print(f"[RAIOS] Application deleted: {app_name} ({target_ns})")
        return

    # Support deleting custom user-deployed container apps
    validate_app_name(name)
    context, default_ns = get_kube_target()
    target_ns = _resolve_target_namespace(default_ns, namespace)
    res = run_kubectl(
        "delete",
        "deployment,service",
        name,
        "-n",
        target_ns,
        "--ignore-not-found=true",
        context=context,
    )
    if not print_result(res):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Application deleted: {name} ({target_ns})")
