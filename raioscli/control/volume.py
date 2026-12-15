import re
import typer
import yaml

from raioscli.control.region import get_kube_target
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    run_kubectl,
)


_NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_volume_name(name: str) -> str:
    if not name or len(name) > 40 or not _NAME_PATTERN.match(name):
        print(
            "[RAIOS] Invalid volume name. Use lowercase letters, numbers, "
            "and hyphens (max 40 chars), e.g. 'bank-data'."
        )
        raise typer.Exit(code=1)
    return name


def pvc_name(name: str) -> str:
    return f"raios-vol-{name}"


def build_pvc_manifest(
    name: str,
    *,
    namespace: str,
    size: str = "1Gi",
    access_mode: str = "ReadWriteOnce",
) -> str:
    res_name = pvc_name(name)
    doc = {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {
            "name": res_name,
            "namespace": namespace,
            "labels": {
                "app.kubernetes.io/managed-by": "raios",
                "raios.io/resource-type": "volume",
                "raios.io/volume": name,
            },
        },
        "spec": {
            "accessModes": [access_mode],
            "resources": {
                "requests": {
                    "storage": size,
                }
            },
        },
    }
    return yaml.safe_dump(doc, sort_keys=False)


def _print_result(result) -> bool:
    if result.stdout:
        print(result.stdout.strip())
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        return False
    return True


def volume_create(name: str, *, size: str = "1Gi") -> None:
    validate_volume_name(name)
    context, namespace = get_kube_target()
    res_name = pvc_name(name)

    manifest = build_pvc_manifest(name, namespace=namespace, size=size)
    result = apply_manifest_yaml(manifest, namespace=namespace, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Volume created: {name} (pvc/{res_name}, {size} in {namespace})")


def volume_list() -> None:
    context, namespace = get_kube_target()
    result = run_kubectl(
        "get",
        "pvc",
        "-n",
        namespace,
        "-l",
        "raios.io/resource-type=volume",
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(result):
        raise typer.Exit(code=1)


def volume_status(name: str) -> None:
    validate_volume_name(name)
    context, namespace = get_kube_target()
    res_name = pvc_name(name)

    result = run_kubectl(
        "get",
        "pvc",
        res_name,
        "-n",
        namespace,
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(result):
        raise typer.Exit(code=1)


def volume_delete(name: str) -> None:
    validate_volume_name(name)
    context, namespace = get_kube_target()
    res_name = pvc_name(name)

    result = run_kubectl(
        "delete",
        "pvc",
        res_name,
        "-n",
        namespace,
        "--ignore-not-found=true",
        context=context,
    )
    if not _print_result(result):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Volume deleted: {name} (pvc/{res_name})")
