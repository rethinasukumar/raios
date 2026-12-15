from pathlib import Path
import shutil

from raioscli.control.region import load_region_config
from raioscli.providers.kubernetes import (
    context_exists,
    current_context,
    default_storage_class,
    docker_available,
    docker_cli_installed,
    docker_runtime_info,
    is_available,
    kubectl_cli_installed,
    kubernetes_version,
    list_nodes,
    namespace_exists,
)


def check_tool(tool_name: str) -> bool:
    return shutil.which(tool_name) is not None


def status_icon(result: bool) -> str:
    return "OK" if result else "MISSING/FAIL"


def doctor() -> None:
    region_file = Path("region.yaml")
    cfg = load_region_config(required=False)
    context = cfg["kubernetes"]["context"]
    system_ns = cfg["kubernetes"]["system_namespace"]
    workloads_ns = cfg["kubernetes"]["workloads_namespace"]

    docker_cli = docker_cli_installed()
    docker_ok = docker_available() if docker_cli else False
    kubectl_cli = kubectl_cli_installed()
    ctx_exists = context_exists(context) if kubectl_cli else False
    k8s_ready = is_available(context=context) if ctx_exists else False
    k8s_ver = kubernetes_version(context=context) if k8s_ready else None
    sc_name = default_storage_class(context=context) if k8s_ready else None
    sys_ns_ready = namespace_exists(namespace=system_ns, context=context) if k8s_ready else False
    wrk_ns_ready = namespace_exists(namespace=workloads_ns, context=context) if k8s_ready else False

    print()
    print("RAIOS Environment Check (Docker Desktop + Kubernetes)")
    print("-" * 64)

    checks = {
        "Python": True,
        "Docker CLI": docker_cli,
        "Docker Desktop": docker_ok,
        "kubectl CLI": kubectl_cli,
        f"Kube Context ({context})": ctx_exists,
        "Kubernetes Ready": k8s_ready,
        "Default StorageClass": sc_name is not None,
        f"Namespace ({system_ns})": sys_ns_ready,
        f"Namespace ({workloads_ns})": wrk_ns_ready,
        "Region Config": region_file.exists(),
        "AWS CLI (optional)": check_tool("aws"),
        "Azure CLI (optional)": check_tool("az"),
        "Google CLI (optional)": check_tool("gcloud"),
    }

    for name, ok in checks.items():
        print(f"{name:<36} [{status_icon(ok)}]")

    if docker_ok:
        info = docker_runtime_info()
        if info:
            print()
            print("Docker Engine")
            print("-" * 64)
            print(f"Server Version : {info.get('server_version', 'unknown')}")
            print(f"Operating Sys  : {info.get('operating_system', 'unknown')}")
            print(f"Engine Target  : {cfg['runtime']['engine']}")

    if kubectl_cli:
        active_ctx = current_context()
        print()
        print("Kubernetes")
        print("-" * 64)
        print(f"Active Context      : {active_ctx or 'none'}")
        print(f"Region Context      : {context}")
        print(f"Kubernetes Version  : {k8s_ver or 'unknown'}")
        print(f"Default StorageClass: {sc_name or 'none'}")
        print(f"Namespaces          : {system_ns}, {workloads_ns}")

    if k8s_ready:
        nodes = list_nodes(context=context)
        if nodes.stdout:
            print()
            print("Cluster Nodes")
            print("-" * 64)
            print(nodes.stdout.strip())

    print()
    overall_ok = docker_ok and k8s_ready
    print(f"Overall Health : [{status_icon(overall_ok)}]")
    print()
