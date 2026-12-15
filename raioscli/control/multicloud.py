from dataclasses import dataclass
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


@dataclass(frozen=True)
class CloudEmulatorSpec:
    cloud: str
    display_name: str
    resource_name: str
    pvc_name: str
    image: str
    port: int
    env_mode_key: str
    env_path_key: str
    services_summary: str
    sdk_hint: str


CLOUD_SPECS: dict[str, CloudEmulatorSpec] = {
    "gcp": CloudEmulatorSpec(
        cloud="gcp",
        display_name="Google Cloud (floci-gcp)",
        resource_name="raios-floci-gcp",
        pvc_name="raios-floci-gcp-data",
        image="floci/floci-gcp:latest",
        port=4588,
        env_mode_key="FLOCI_GCP_STORAGE_MODE",
        env_path_key="FLOCI_GCP_STORAGE_PERSISTENT_PATH",
        services_summary="Cloud Storage (GCS), Pub/Sub, Firestore, Datastore, Secret Manager, KMS, IAM, Cloud Logging, Cloud Run",
        sdk_hint="STORAGE_EMULATOR_HOST=http://127.0.0.1:4588  PUBSUB_EMULATOR_HOST=127.0.0.1:4588  FIRESTORE_EMULATOR_HOST=127.0.0.1:4588",
    ),
    "azure": CloudEmulatorSpec(
        cloud="azure",
        display_name="Microsoft Azure (floci-az)",
        resource_name="raios-floci-azure",
        pvc_name="raios-floci-azure-data",
        image="floci/floci-az:latest",
        port=4577,
        env_mode_key="FLOCI_AZ_STORAGE_MODE",
        env_path_key="FLOCI_AZ_STORAGE_PERSISTENT_PATH",
        services_summary="Blob Storage, Queue Storage, Table Storage, Key Vault, Service Bus, Event Hubs, Cosmos DB, Azure Functions",
        sdk_hint="AZURE_ENDPOINT_URL=http://127.0.0.1:4577",
    ),
}


def cloud_endpoint_url(cloud: str, system_namespace: str) -> str:
    spec = CLOUD_SPECS[cloud]
    return f"http://{spec.resource_name}.{system_namespace}.svc.cluster.local:{spec.port}"


def build_cloud_emulator_manifests(
    cloud: str,
    *,
    system_namespace: str,
    image: str | None = None,
    storage_size: str = "1Gi",
) -> str:
    spec = CLOUD_SPECS[cloud]
    resolved_image = image or spec.image
    labels = {
        "app": spec.resource_name,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": f"{cloud}-compatibility",
        "raios.io/cloud": cloud,
        "raios.io/engine": f"floci-{cloud}",
    }

    docs = [
        {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {
                "name": spec.pvc_name,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "accessModes": ["ReadWriteOnce"],
                "resources": {"requests": {"storage": storage_size}},
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": spec.resource_name,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "type": "ClusterIP",
                "selector": {"app": spec.resource_name},
                "ports": [
                    {
                        "name": "gateway",
                        "port": spec.port,
                        "targetPort": "gateway",
                    }
                ],
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "name": spec.resource_name,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "selector": {"matchLabels": {"app": spec.resource_name}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "name": spec.resource_name,
                                "image": resolved_image,
                                "ports": [
                                    {"name": "gateway", "containerPort": spec.port}
                                ],
                                "env": [
                                    {"name": "PORT", "value": str(spec.port)},
                                    {"name": "FLOCI_STORAGE_MODE", "value": "hybrid"},
                                    {"name": "FLOCI_STORAGE_PERSISTENT_PATH", "value": "/app/data"},
                                    {"name": spec.env_mode_key, "value": "hybrid"},
                                    {"name": spec.env_path_key, "value": "/app/data"},
                                ],
                                "resources": {
                                    "requests": {"cpu": "100m", "memory": "128Mi"},
                                    "limits": {"cpu": "500m", "memory": "512Mi"},
                                },
                                "readinessProbe": {
                                    "tcpSocket": {"port": "gateway"},
                                    "initialDelaySeconds": 5,
                                    "periodSeconds": 5,
                                },
                                "livenessProbe": {
                                    "tcpSocket": {"port": "gateway"},
                                    "initialDelaySeconds": 15,
                                    "periodSeconds": 10,
                                },
                                "volumeMounts": [
                                    {"name": "data", "mountPath": "/app/data"}
                                ],
                            }
                        ],
                        "volumes": [
                            {
                                "name": "data",
                                "persistentVolumeClaim": {"claimName": spec.pvc_name},
                            }
                        ],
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


def cloud_enable(
    cloud: str,
    *,
    image: str | None = None,
    size: str = "1Gi",
    wait: bool = True,
    timeout: str = "180s",
) -> None:
    spec = CLOUD_SPECS[cloud]
    context, system_ns, _ = get_kube_namespaces()
    ensure_namespace(namespace=system_ns, context=context)

    manifest = build_cloud_emulator_manifests(
        cloud,
        system_namespace=system_ns,
        image=image,
        storage_size=size,
    )
    res = apply_manifest_yaml(manifest, namespace=system_ns, context=context)
    if not _print_result(res):
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for {spec.display_name} (deployment/{spec.resource_name})...")
        rollout = wait_for_rollout(
            spec.resource_name,
            namespace=system_ns,
            context=context,
            timeout=timeout,
        )
        if not _print_result(rollout):
            raise typer.Exit(code=1)

    print()
    print(f"RAIOS {cloud.upper()} COMPATIBILITY ENABLED ({spec.display_name})")
    print("-" * 58)
    print(f"Image             : {image or spec.image}")
    print(f"Persistence       : hybrid PVC ({spec.pvc_name}, {size})")
    print(f"Cluster Endpoint  : {cloud_endpoint_url(cloud, system_ns)}")
    print(
        f"Host Port-Forward : kubectl -n {system_ns} port-forward "
        f"svc/{spec.resource_name} {spec.port}:{spec.port}"
    )
    print(f"SDK Env Hint      : {spec.sdk_hint}")
    print()


def cloud_status(cloud: str) -> None:
    spec = CLOUD_SPECS[cloud]
    context, system_ns, _ = get_kube_namespaces()
    res = run_kubectl(
        "get",
        "deployment",
        spec.resource_name,
        "-n",
        system_ns,
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    svc = get_service_endpoint(spec.resource_name, namespace=system_ns, context=context)
    print()
    print(f"Engine   : {spec.display_name} ({spec.image})")
    print(f"Endpoint : {cloud_endpoint_url(cloud, system_ns)}")
    if svc:
        print(f"Service  : {svc}")


def cloud_endpoint(cloud: str) -> None:
    spec = CLOUD_SPECS[cloud]
    _, system_ns, _ = get_kube_namespaces()
    print(f"Cluster Endpoint  : {cloud_endpoint_url(cloud, system_ns)}")
    print(f"Host Local URL    : http://127.0.0.1:{spec.port}")
    print(
        f"Port-Forward Cmd  : kubectl -n {system_ns} port-forward "
        f"svc/{spec.resource_name} {spec.port}:{spec.port}"
    )
    print(f"SDK Env Hint      : {spec.sdk_hint}")


def cloud_services(cloud: str) -> None:
    spec = CLOUD_SPECS[cloud]
    print()
    print(f"RAIOS {cloud.upper()} COMPATIBILITY ({spec.display_name})")
    print("-" * 72)
    print(f"Port     : {spec.port}")
    print(f"Services : {spec.services_summary}")
    print(f"SDK Hint : {spec.sdk_hint}")
    print()


def cloud_disable(cloud: str, *, delete_data: bool = False) -> None:
    spec = CLOUD_SPECS[cloud]
    context, system_ns, _ = get_kube_namespaces()
    kinds = "deployment,service,pvc" if delete_data else "deployment,service"
    res = run_kubectl(
        "delete",
        kinds,
        "-n",
        system_ns,
        "-l",
        f"raios.io/cloud={cloud}",
        "--ignore-not-found=true",
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    if delete_data:
        print(f"[RAIOS] {spec.display_name} disabled and persistent PVC deleted.")
    else:
        print(f"[RAIOS] {spec.display_name} disabled (PVC preserved; pass --delete-data to wipe).")
