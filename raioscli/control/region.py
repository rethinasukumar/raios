from pathlib import Path
from typing import Any
import typer
import yaml

from raioscli.providers.kubernetes import (
    DEFAULT_CONTEXT,
    DEFAULT_SYSTEM_NAMESPACE,
    DEFAULT_WORKLOADS_NAMESPACE,
)

DEFAULT_REGION: dict[str, Any] = {
    "region": {
        "name": "ap-sg-1",
        "provider": "docker-desktop",
    },
    "runtime": {
        "engine": "docker-vmm",
    },
    "kubernetes": {
        "context": DEFAULT_CONTEXT,
        "system_namespace": DEFAULT_SYSTEM_NAMESPACE,
        "workloads_namespace": DEFAULT_WORKLOADS_NAMESPACE,
    },
}


def load_region_config(
    filename: str = "region.yaml",
    *,
    required: bool = False,
) -> dict[str, Any]:
    """
    Load region.yaml and merge with MVP defaults.
    Supports legacy `kubernetes.namespace` as an alias for `workloads_namespace`.
    """
    target = Path(filename)

    if not target.exists():
        if required:
            print(f"[RAIOS] {filename} not found. Run 'raios region init' first.")
            raise typer.Exit(code=1)
        return {
            "region": dict(DEFAULT_REGION["region"]),
            "runtime": dict(DEFAULT_REGION["runtime"]),
            "kubernetes": dict(DEFAULT_REGION["kubernetes"]),
        }

    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    raw_k8s = dict(raw.get("kubernetes") or {})
    if "namespace" in raw_k8s and "workloads_namespace" not in raw_k8s:
        raw_k8s["workloads_namespace"] = raw_k8s["namespace"]

    return {
        "region": {
            **DEFAULT_REGION["region"],
            **(raw.get("region") or {}),
        },
        "runtime": {
            **DEFAULT_REGION["runtime"],
            **(raw.get("runtime") or {}),
        },
        "kubernetes": {
            **DEFAULT_REGION["kubernetes"],
            **raw_k8s,
        },
    }


def get_kube_target(filename: str = "region.yaml") -> tuple[str, str]:
    """
    Return (context, workloads_namespace) from region.yaml or defaults.
    """
    cfg = load_region_config(filename, required=False)
    k8s = cfg["kubernetes"]
    return k8s["context"], k8s["workloads_namespace"]


def get_kube_namespaces(filename: str = "region.yaml") -> tuple[str, str, str]:
    """
    Return (context, system_namespace, workloads_namespace).
    """
    cfg = load_region_config(filename, required=False)
    k8s = cfg["kubernetes"]
    return k8s["context"], k8s["system_namespace"], k8s["workloads_namespace"]


def init_region(filename: str = "region.yaml", *, name: str | None = None) -> None:
    """
    Create a local region.yaml definition without deploying anything.
    If --name is provided, sets (or updates) region.name.
    """
    target = Path(filename)

    if target.exists():
        if name:
            cfg = load_region_config(filename, required=False)
            cfg["region"]["name"] = name.strip()
            with open(target, "w", encoding="utf-8") as f:
                yaml.safe_dump(cfg, f, sort_keys=False)
            print(f"[RAIOS] Updated {filename} (region={cfg['region']['name']})")
            return
        print(f"[RAIOS] {filename} already exists.")
        return

    cfg = {
        "region": {**DEFAULT_REGION["region"]},
        "runtime": {**DEFAULT_REGION["runtime"]},
        "kubernetes": {**DEFAULT_REGION["kubernetes"]},
    }
    if name:
        cfg["region"]["name"] = name.strip()

    with open(target, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)

    print(f"[RAIOS] Created {filename} (region={cfg['region']['name']})")


def show_region(filename: str = "region.yaml") -> None:
    """
    Display region configuration.
    """
    cfg = load_region_config(filename, required=True)

    print()
    print("RAIOS REGION")
    print("-" * 44)
    print(f"Name                : {cfg['region']['name']}")
    print(f"Provider            : {cfg['region']['provider']}")
    print(f"Runtime             : {cfg['runtime']['engine']}")
    print(f"Context             : {cfg['kubernetes']['context']}")
    print(f"System Namespace    : {cfg['kubernetes']['system_namespace']}")
    print(f"Workloads Namespace : {cfg['kubernetes']['workloads_namespace']}")
    print()
