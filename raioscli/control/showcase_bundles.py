from pathlib import Path
from typing import Any
import typer
import yaml

from raioscli.control.ingress import ensure_ingress_route
from raioscli.control.region import get_kube_namespaces, load_region_config
from raioscli.control.storage import STORE_SECRET_NAME
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    get_service_endpoint,
    run_kubectl,
    wait_for_rollout,
)


PLANT_DNA_NAME = "plant-dna"
SPACE_LAB_NAME = "space-lab"
PYTHON_RUNTIME_IMAGE = "python:3.12-slim"

SHOWCASE_SPECS: dict[str, dict[str, Any]] = {
    PLANT_DNA_NAME: {
        "title": "RAIOS Life Sciences — Plant DNA Detective",
        "app_file": "plant_dna_app.py",
        "ui_file": "plant_dna_ui.html",
        "pip_packages": "fastapi uvicorn boto3",
        "port": 8000,
    },
    SPACE_LAB_NAME: {
        "title": "RAIOS Space Lab — Moon Photo Explorer",
        "app_file": "space_lab_app.py",
        "ui_file": "space_lab_ui.html",
        "pip_packages": "fastapi uvicorn pillow boto3",
        "port": 8000,
    },
}


def build_showcase_manifests(
    name: str,
    *,
    workloads_namespace: str,
    region_name: str | None = None,
) -> str:
    if name not in SHOWCASE_SPECS:
        raise ValueError(f"Unknown showcase bundle: {name}")
    spec = SHOWCASE_SPECS[name]
    bundles_dir = Path(__file__).resolve().parents[1] / "bundles"
    app_src = (bundles_dir / spec["app_file"]).read_text(encoding="utf-8")
    ui_src = (bundles_dir / spec["ui_file"]).read_text(encoding="utf-8")

    if region_name is None:
        cfg = load_region_config(required=False)
        region_name = (cfg.get("region") or {}).get("name", "ap-sg-1")

    cm_name = f"{name}-code"
    port = int(spec["port"])
    labels = {
        "app": name,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "application",
        "raios.io/bundle": name,
    }

    docs = [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": cm_name, "namespace": workloads_namespace, "labels": labels},
            "data": {"app.py": app_src, "index.html": ui_src},
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": name, "namespace": workloads_namespace, "labels": labels},
            "spec": {
                "type": "ClusterIP",
                "selector": {"app": name},
                "ports": [{"name": "http", "port": port, "targetPort": "http"}],
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": name, "namespace": workloads_namespace, "labels": labels},
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": {"app": name}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "name": name,
                                "image": PYTHON_RUNTIME_IMAGE,
                                "imagePullPolicy": "IfNotPresent",
                                "workingDir": "/app",
                                "command": [
                                    "sh",
                                    "-c",
                                    (
                                        f"pip install --no-cache-dir --quiet {spec['pip_packages']} && "
                                        f"exec uvicorn app:app --host 0.0.0.0 --port {port}"
                                    ),
                                ],
                                "ports": [{"name": "http", "containerPort": port}],
                                "env": [
                                    {"name": "RAIOS_REGION", "value": region_name},
                                    {
                                        "name": "POD_NAME",
                                        "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}},
                                    },
                                ],
                                "envFrom": [
                                    {"secretRef": {"name": STORE_SECRET_NAME, "optional": True}},
                                ],
                                "resources": {
                                    "requests": {"cpu": "50m", "memory": "96Mi"},
                                    "limits": {"cpu": "500m", "memory": "384Mi"},
                                },
                                "startupProbe": {
                                    "httpGet": {"path": "/health", "port": "http"},
                                    "failureThreshold": 36,
                                    "periodSeconds": 5,
                                    "timeoutSeconds": 5,
                                },
                                "readinessProbe": {
                                    "httpGet": {"path": "/ready", "port": "http"},
                                    "initialDelaySeconds": 5,
                                    "periodSeconds": 10,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "volumeMounts": [{"name": "code", "mountPath": "/app"}],
                            }
                        ],
                        "volumes": [{"name": "code", "configMap": {"name": cm_name}}],
                    },
                },
            },
        },
    ]
    return yaml.safe_dump_all(docs, sort_keys=False)


def deploy_showcase_bundle(name: str, *, namespace: str | None = None, wait: bool = True, timeout: str = "240s") -> None:
    context, _, default_ns = get_kube_namespaces()
    target_ns = namespace or default_ns
    spec = SHOWCASE_SPECS[name]

    manifest = build_showcase_manifests(name, workloads_namespace=target_ns)
    res = apply_manifest_yaml(manifest, namespace=target_ns, context=context)
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for rollout of deployment/{name} in {target_ns}...")
        roll = wait_for_rollout(name, namespace=target_ns, context=context, timeout=timeout)
        if roll.stdout:
            print(roll.stdout.strip())
        if roll.returncode != 0:
            if roll.stderr:
                print(roll.stderr.strip())
            raise typer.Exit(code=1)

    endpoint = get_service_endpoint(name, namespace=target_ns, context=context)
    ingress_url = ensure_ingress_route(name, port=int(spec["port"]), namespace=target_ns)
    print(f"\n{spec['title'].upper()} DEPLOYED")
    print("-" * 58)
    print(f"Application : deployment/{name} ({target_ns})")
    if endpoint:
        print(f"Service     : {endpoint}")
    if ingress_url:
        print(f"Web UI      : {ingress_url}/  (auto-exposed via RAIOS Ingress)\n")
    else:
        print(f"Expose URL  : raios ingress expose {name} --port {spec['port']}  ->  http://{name}.localhost:8090/\n")


def delete_showcase_bundle(name: str, *, namespace: str | None = None) -> None:
    context, _, default_ns = get_kube_namespaces()
    target_ns = namespace or default_ns
    res = run_kubectl(
        "delete",
        "deployment,service,configmap",
        "-n",
        target_ns,
        "-l",
        f"raios.io/bundle={name}",
        "--ignore-not-found=true",
        context=context,
    )
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)
    print(f"[RAIOS] Deleted showcase app '{name}' ({target_ns}).")
