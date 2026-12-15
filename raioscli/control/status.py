from raioscli.control.region import load_region_config
from raioscli.providers.kubernetes import (
    default_storage_class,
    docker_available,
    is_available,
    kubernetes_version,
    list_nodes,
    list_workloads,
    namespace_exists,
)


def region_status(filename: str = "region.yaml") -> None:
    cfg = load_region_config(filename, required=False)
    region_name = cfg["region"]["name"]
    engine = cfg["runtime"]["engine"]
    context = cfg["kubernetes"]["context"]
    system_ns = cfg["kubernetes"]["system_namespace"]
    workloads_ns = cfg["kubernetes"]["workloads_namespace"]

    docker_ok = docker_available()
    k8s_ok = is_available(context=context)
    k8s_ver = kubernetes_version(context=context) if k8s_ok else None
    sc_name = default_storage_class(context=context) if k8s_ok else None
    sys_ns_ok = namespace_exists(namespace=system_ns, context=context) if k8s_ok else False
    wrk_ns_ok = namespace_exists(namespace=workloads_ns, context=context) if k8s_ok else False

    print()
    print("RAIOS REGION STATUS")
    print("-" * 54)
    print(f"Region              : {region_name}")
    print(f"Provider            : {cfg['region']['provider']} ({engine})")
    print(f"Context             : {context}")
    print(f"Docker              : {'Running' if docker_ok else 'Unavailable'}")
    print(f"Cluster             : {'Ready' if k8s_ok else 'Unavailable'}")
    print(f"Kubernetes Version  : {k8s_ver or 'Unknown'}")
    print(f"Default StorageClass: {sc_name or 'None'}")
    print(f"System Namespace    : {system_ns} ({'Ready' if sys_ns_ok else 'Not Deployed'})")
    print(f"Workloads Namespace : {workloads_ns} ({'Ready' if wrk_ns_ok else 'Not Deployed'})")

    if k8s_ok:
        nodes = list_nodes(context=context)
        if nodes.stdout:
            print()
            print("Nodes:")
            print(nodes.stdout.strip())

    if wrk_ns_ok:
        workloads = list_workloads(namespace=workloads_ns, context=context)
        if workloads.stdout:
            print()
            print(f"Workloads ({workloads_ns}):")
            print(workloads.stdout.strip())

    print()
