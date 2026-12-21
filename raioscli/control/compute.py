"""
VM-style Linux compute instances backed by Kubernetes StatefulSets + PVCs.
Provides an EC2 / Compute Engine / Azure VM developer experience locally
(start, stop, ssh, persistent /workspace disk) without hypervisor overhead.
"""

import re
import typer
import yaml

from raioscli.control.region import get_kube_target
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    exec_interactive,
    run_kubectl,
    wait_for_statefulset_rollout,
)


OS_IMAGES: dict[str, str] = {
    "ubuntu": "ubuntu:24.04",
    "amazonlinux": "amazonlinux:2023",
    "alpine": "alpine:3.20",
    "debian": "debian:bookworm-slim",
}

INSTANCE_SIZES: dict[str, dict[str, dict[str, str]]] = {
    "small": {
        "requests": {"cpu": "100m", "memory": "128Mi"},
        "limits": {"cpu": "500m", "memory": "512Mi"},
    },
    "medium": {
        "requests": {"cpu": "250m", "memory": "256Mi"},
        "limits": {"cpu": "1000m", "memory": "1Gi"},
    },
    "large": {
        "requests": {"cpu": "500m", "memory": "512Mi"},
        "limits": {"cpu": "2000m", "memory": "2Gi"},
    },
}

_NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_instance_name(name: str) -> str:
    if not name or len(name) > 40 or not _NAME_PATTERN.match(name):
        print(
            "[RAIOS] Invalid instance name. Use lowercase letters, numbers, "
            "and hyphens (max 40 chars), e.g. 'devbox'."
        )
        raise typer.Exit(code=1)
    return name


def instance_resource_name(name: str) -> str:
    return f"raios-vm-{name}"


def build_instance_manifests(
    name: str,
    *,
    namespace: str,
    os_name: str = "ubuntu",
    size: str = "small",
    disk: str = "2Gi",
) -> str:
    image = OS_IMAGES.get(os_name.lower(), os_name)
    resources = INSTANCE_SIZES.get(size.lower())
    if not resources:
        available = ", ".join(INSTANCE_SIZES)
        raise ValueError(f"Unknown instance size '{size}' (available: {available})")

    res_name = instance_resource_name(name)
    labels = {
        "app": res_name,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "instance",
        "raios.io/instance": name,
        "raios.io/os": os_name.lower() if os_name.lower() in OS_IMAGES else "custom",
        "raios.io/size": size.lower(),
        "raios.io/default-user": "raios-user",
    }

    bootstrap_cmd = (
        "if ! id raios-user >/dev/null 2>&1; then "
        "(useradd -m -s /bin/bash raios-user 2>/dev/null || adduser -D -s /bin/sh raios-user 2>/dev/null || true); "
        "fi; "
        "chown -R raios-user /workspace 2>/dev/null || true; "
        "while true; do sleep 3600; done"
    )

    docs = [
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": res_name,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": {
                "clusterIP": "None",
                "selector": {"app": res_name},
            },
        },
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
                        "hostname": name,
                        "automountServiceAccountToken": False,
                        "containers": [
                            {
                                "name": "instance",
                                "image": image,
                                "command": ["sh", "-c", bootstrap_cmd],
                                "workingDir": "/workspace",
                                "resources": resources,
                                "volumeMounts": [
                                    {"name": "disk", "mountPath": "/workspace"}
                                ],
                            }
                        ],
                    },
                },
                "volumeClaimTemplates": [
                    {
                        "metadata": {"name": "disk", "labels": labels},
                        "spec": {
                            "accessModes": ["ReadWriteOnce"],
                            "resources": {"requests": {"storage": disk}},
                        },
                    }
                ],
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


def compute_create(
    name: str,
    *,
    os_name: str = "ubuntu",
    size: str = "small",
    disk: str = "2Gi",
    wait: bool = True,
    timeout: str = "180s",
) -> None:
    validate_instance_name(name)
    context, namespace = get_kube_target()
    res_name = instance_resource_name(name)

    try:
        manifest = build_instance_manifests(
            name,
            namespace=namespace,
            os_name=os_name,
            size=size,
            disk=disk,
        )
    except ValueError as exc:
        print(f"[RAIOS] {exc}")
        raise typer.Exit(code=1)

    res = apply_manifest_yaml(manifest, namespace=namespace, context=context)
    if not _print_result(res):
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Starting compute instance '{name}' (statefulset/{res_name})...")
        rollout = wait_for_statefulset_rollout(
            res_name,
            namespace=namespace,
            context=context,
            timeout=timeout,
        )
        if not _print_result(rollout):
            raise typer.Exit(code=1)

    print(f"[RAIOS] Compute instance ready: {name} (os={os_name}, size={size}, disk={disk} at /workspace)")
    print(f"[RAIOS] Connect               : raios compute ssh {name}")


def compute_start(name: str, *, wait: bool = True, timeout: str = "120s") -> None:
    validate_instance_name(name)
    context, namespace = get_kube_target()
    res_name = instance_resource_name(name)

    res = run_kubectl(
        "scale",
        f"statefulset/{res_name}",
        "--replicas=1",
        "-n",
        namespace,
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    if wait:
        rollout = wait_for_statefulset_rollout(res_name, namespace=namespace, context=context, timeout=timeout)
        if not _print_result(rollout):
            raise typer.Exit(code=1)

    print(f"[RAIOS] Compute instance started: {name}")


def compute_stop(name: str) -> None:
    validate_instance_name(name)
    context, namespace = get_kube_target()
    res_name = instance_resource_name(name)

    res = run_kubectl(
        "scale",
        f"statefulset/{res_name}",
        "--replicas=0",
        "-n",
        namespace,
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Compute instance stopped: {name} (persistent /workspace disk preserved)")


def compute_ssh(name: str, *, as_root: bool = False) -> None:
    validate_instance_name(name)
    context, namespace = get_kube_target()
    res_name = instance_resource_name(name)

    if as_root:
        print(f"[RAIOS] Connecting to compute instance '{name}' as root (break-glass)...")
        shell_cmd = "command -v bash >/dev/null && exec bash || exec sh"
    else:
        print(f"[RAIOS] Connecting to compute instance '{name}' as raios-user (Zero-Trust non-root)...")
        shell_cmd = (
            "if id raios-user >/dev/null 2>&1; then "
            "  if command -v bash >/dev/null 2>&1; then exec su -s /bin/bash raios-user -c 'cd /workspace && exec bash'; "
            "  else exec su -s /bin/sh raios-user -c 'cd /workspace && exec sh'; fi; "
            "else "
            "  command -v bash >/dev/null && exec bash || exec sh; "
            "fi"
        )

    code = exec_interactive(
        f"statefulset/{res_name}",
        ["sh", "-c", shell_cmd],
        namespace=namespace,
        context=context,
    )
    if code != 0:
        raise typer.Exit(code=code)


def compute_delete(name: str, *, delete_data: bool = False) -> None:
    validate_instance_name(name)
    context, namespace = get_kube_target()
    res_name = instance_resource_name(name)

    res = run_kubectl(
        "delete",
        "statefulset,service",
        res_name,
        "-n",
        namespace,
        "--ignore-not-found=true",
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    if delete_data:
        pvc_res = run_kubectl(
            "delete",
            "pvc",
            "-n",
            namespace,
            "-l",
            f"raios.io/instance={name}",
            "--ignore-not-found=true",
            context=context,
        )
        if not _print_result(pvc_res):
            raise typer.Exit(code=1)
        print(f"[RAIOS] Compute instance deleted with disk PVC: {name}")
    else:
        print(
            f"[RAIOS] Compute instance deleted: {name} "
            "(persistent /workspace disk preserved; pass --delete-data to wipe)"
        )
