import json
from typing import Any
import urllib.request
import typer
import yaml

from raioscli.control.region import get_kube_namespaces
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    run_kubectl,
    wait_for_statefulset_rollout,
)


REGISTRY_IMAGE = "registry:2"
REGISTRY_RESOURCE_NAME = "raios-registry"
REGISTRY_PORT = 5000


def build_registry_manifests(
    *,
    system_namespace: str,
    port: int = REGISTRY_PORT,
    storage_size: str = "5Gi",
    image: str = REGISTRY_IMAGE,
) -> str:
    """
    Build persistent private OCI Container Registry manifests (LoadBalancer Service +
    StatefulSet + PVC ~15 MiB RAM) in raios-system.
    Maps to AWS ECR / GCP Artifact Registry / Azure ACR.
    """
    labels = {
        "app": REGISTRY_RESOURCE_NAME,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "registry",
        "raios.io/engine": "oci-registry",
    }

    docs: list[dict[str, Any]] = [
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": REGISTRY_RESOURCE_NAME,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "type": "LoadBalancer",
                "selector": {"app": REGISTRY_RESOURCE_NAME},
                "ports": [
                    {
                        "name": "registry",
                        "port": port,
                        "targetPort": "registry",
                    }
                ],
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "StatefulSet",
            "metadata": {
                "name": REGISTRY_RESOURCE_NAME,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "serviceName": REGISTRY_RESOURCE_NAME,
                "replicas": 1,
                "selector": {"matchLabels": {"app": REGISTRY_RESOURCE_NAME}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "name": "registry",
                                "image": image,
                                "imagePullPolicy": "IfNotPresent",
                                "ports": [{"name": "registry", "containerPort": 5000}],
                                "env": [
                                    {"name": "REGISTRY_STORAGE_DELETE_ENABLED", "value": "true"},
                                ],
                                "resources": {
                                    "requests": {"cpu": "25m", "memory": "24Mi"},
                                    "limits": {"cpu": "250m", "memory": "192Mi"},
                                },
                                "readinessProbe": {
                                    "httpGet": {"path": "/v2/", "port": "registry"},
                                    "initialDelaySeconds": 3,
                                    "periodSeconds": 10,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "livenessProbe": {
                                    "httpGet": {"path": "/v2/", "port": "registry"},
                                    "initialDelaySeconds": 15,
                                    "periodSeconds": 15,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "volumeMounts": [
                                    {"name": "data", "mountPath": "/var/lib/registry"}
                                ],
                            }
                        ]
                    },
                },
                "volumeClaimTemplates": [
                    {
                        "metadata": {"name": "data", "labels": labels},
                        "spec": {
                            "accessModes": ["ReadWriteOnce"],
                            "resources": {"requests": {"storage": storage_size}},
                        },
                    }
                ],
            },
        },
    ]
    return yaml.safe_dump_all(docs, sort_keys=False)


def _registry_get_json(path: str, *, port: int = REGISTRY_PORT) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=3.0) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:
        return {}


def registry_enable(
    *,
    port: int = REGISTRY_PORT,
    size: str = "5Gi",
    wait: bool = True,
    timeout: str = "120s",
) -> None:
    context, system_ns, _ = get_kube_namespaces()
    manifest = build_registry_manifests(
        system_namespace=system_ns,
        port=port,
        storage_size=size,
    )
    res = apply_manifest_yaml(manifest, namespace=system_ns, context=context)
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for Private Registry (statefulset/{REGISTRY_RESOURCE_NAME})...")
        roll = wait_for_statefulset_rollout(
            REGISTRY_RESOURCE_NAME,
            namespace=system_ns,
            context=context,
            timeout=timeout,
        )
        if roll.stdout:
            print(roll.stdout.strip())
        if roll.returncode != 0:
            if roll.stderr:
                print(roll.stderr.strip())
            raise typer.Exit(code=1)

    print("\nRAIOS PRIVATE CONTAINER REGISTRY ENABLED (OCI / ECR-Compatible)")
    print("------------------------------------------------------------------")
    print(f"Engine           : {REGISTRY_IMAGE} (~24 MiB RAM, {size} PVC)")
    print(f"Host Push URL    : localhost:{port}")
    print(f"Cluster Pull URL : {REGISTRY_RESOURCE_NAME}.{system_ns}.svc.cluster.local:{port}")
    print("Example workflow :")
    print(f"  docker build -t localhost:{port}/my-api:v1 .")
    print(f"  docker push localhost:{port}/my-api:v1")
    print(f"  raios app deploy my-api --image localhost:{port}/my-api:v1 --port 8000\n")


def registry_status_data(*, port: int = REGISTRY_PORT) -> dict[str, Any]:
    context, system_ns, _ = get_kube_namespaces()
    sts = run_kubectl(
        "get",
        "statefulset",
        REGISTRY_RESOURCE_NAME,
        "-n",
        system_ns,
        "-o",
        "json",
        context=context,
        timeout=5,
    )
    if sts.returncode != 0 or not sts.stdout.strip():
        return {
            "enabled": False,
            "ready": False,
            "state": "Disabled",
            "endpoint": f"localhost:{port}",
            "repositories": [],
        }

    try:
        obj = json.loads(sts.stdout)
        desired = (obj.get("spec") or {}).get("replicas", 1)
        ready_cnt = (obj.get("status") or {}).get("readyReplicas", 0)
        ready = ready_cnt >= desired and desired > 0
        state = "Ready" if ready else "Starting"
    except json.JSONDecodeError:
        ready = False
        state = "Unknown"

    repos_out: list[dict[str, Any]] = []
    if ready:
        cat = _registry_get_json("/v2/_catalog", port=port)
        for repo in cat.get("repositories") or []:
            tags_data = _registry_get_json(f"/v2/{repo}/tags/list", port=port)
            repos_out.append({"name": repo, "tags": tags_data.get("tags") or []})

    return {
        "enabled": True,
        "ready": ready,
        "state": state,
        "engine": REGISTRY_IMAGE,
        "endpoint": f"localhost:{port}",
        "cluster_endpoint": f"{REGISTRY_RESOURCE_NAME}.{system_ns}.svc.cluster.local:{port}",
        "repositories": repos_out,
    }


def registry_list() -> None:
    data = registry_status_data()
    print(f"\nRAIOS PRIVATE CONTAINER REGISTRY ({data['state']} • {data['endpoint']})")
    print("------------------------------------------------------------------")
    if not data["enabled"]:
        print("Registry not enabled. Run: raios registry enable\n")
        return
    repos = data["repositories"]
    if not repos:
        print(f"No images pushed yet. Push one with: docker push {data['endpoint']}/my-api:v1\n")
        return

    print(f"{'Repository':<34}{'Tags'}")
    print("------------------------------------------------------------------")
    for r in repos:
        print(f"{r['name']:<34}{', '.join(r['tags']) or '-'}")
    print("")


def registry_disable(*, delete_data: bool = False) -> None:
    context, system_ns, _ = get_kube_namespaces()
    for kind in ("statefulset", "service"):
        run_kubectl(
            "delete",
            kind,
            REGISTRY_RESOURCE_NAME,
            "-n",
            system_ns,
            "--ignore-not-found=true",
            context=context,
        )
    if delete_data:
        run_kubectl(
            "delete",
            "pvc",
            f"data-{REGISTRY_RESOURCE_NAME}-0",
            "-n",
            system_ns,
            "--ignore-not-found=true",
            context=context,
        )
        print("[RAIOS] Disabled Private Registry and deleted image storage PVC.")
    else:
        print(
            "[RAIOS] Disabled Private Registry (image PVC 'data-raios-registry-0' preserved; "
            "pass --delete-data to remove)."
        )
