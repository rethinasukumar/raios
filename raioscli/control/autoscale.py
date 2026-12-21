import json
from typing import Any
import typer
import yaml

from raioscli.control.app import _resolve_deployment_name
from raioscli.control.compute import instance_resource_name
from raioscli.control.region import get_kube_target
from raioscli.providers.kubernetes import apply_manifest_yaml, run_kubectl


def build_hpa_manifest(
    name: str,
    *,
    namespace: str,
    target_kind: str = "Deployment",
    target_name: str,
    min_replicas: int = 1,
    max_replicas: int = 4,
    cpu_percent: int = 60,
) -> str:
    """
    Build a native Kubernetes autoscaling/v2 HorizontalPodAutoscaler targeting
    either a Deployment (app) or StatefulSet (compute ASG).
    """
    hpa_name = f"raios-hpa-{name}"
    labels = {
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "autoscale",
        "raios.io/target": name,
        "raios.io/target-kind": target_kind.lower(),
    }
    doc = {
        "apiVersion": "autoscaling/v2",
        "kind": "HorizontalPodAutoscaler",
        "metadata": {
            "name": hpa_name,
            "namespace": namespace,
            "labels": labels,
        },
        "spec": {
            "scaleTargetRef": {
                "apiVersion": "apps/v1",
                "kind": target_kind,
                "name": target_name,
            },
            "minReplicas": int(min_replicas),
            "maxReplicas": int(max_replicas),
            "metrics": [
                {
                    "type": "Resource",
                    "resource": {
                        "name": "cpu",
                        "target": {
                            "type": "Utilization",
                            "averageUtilization": int(cpu_percent),
                        },
                    },
                }
            ],
        },
    }
    return yaml.safe_dump(doc, sort_keys=False)


def autoscale_set(
    name: str,
    *,
    kind: str = "app",
    min_replicas: int = 1,
    max_replicas: int = 4,
    cpu_percent: int = 60,
) -> dict[str, Any]:
    if min_replicas < 1 or max_replicas < min_replicas:
        print("[RAIOS] Invalid replica bounds (require 1 <= min <= max).")
        raise typer.Exit(code=1)
    if cpu_percent < 10 or cpu_percent > 100:
        print("[RAIOS] Target CPU utilization must be between 10 and 100.")
        raise typer.Exit(code=1)

    k = kind.strip().lower()
    if k in ("compute", "instance", "vm", "statefulset"):
        target_kind = "StatefulSet"
        target_name = instance_resource_name(name)
    else:
        target_kind = "Deployment"
        target_name = _resolve_deployment_name(name)

    context, namespace = get_kube_target()
    manifest = build_hpa_manifest(
        name,
        namespace=namespace,
        target_kind=target_kind,
        target_name=target_name,
        min_replicas=min_replicas,
        max_replicas=max_replicas,
        cpu_percent=cpu_percent,
    )
    res = apply_manifest_yaml(manifest, namespace=namespace, context=context)
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    print(
        f"[RAIOS] Autoscaling enabled for {target_kind}/{target_name}: "
        f"min={min_replicas}, max={max_replicas}, target CPU={cpu_percent}% (powered by metrics-server)."
    )
    return {
        "name": f"raios-hpa-{name}",
        "target_kind": target_kind,
        "target_name": target_name,
        "min_replicas": min_replicas,
        "max_replicas": max_replicas,
        "cpu_percent": cpu_percent,
    }


def autoscale_list() -> None:
    context, namespace = get_kube_target()
    res = run_kubectl(
        "get",
        "hpa",
        "-n",
        namespace,
        "-l",
        "app.kubernetes.io/managed-by=raios",
        "-o",
        "json",
        context=context,
    )
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    items = json.loads(res.stdout or "{}").get("items") or []
    print("\nRAIOS AUTOSCALING POLICIES (HPA / ASG)")
    print("----------------------------------------------------------------------------")
    if not items:
        print("No autoscaling policies configured. Create one with:")
        print("  raios autoscale set synthetic-bank --min 1 --max 4 --cpu 60\n")
        return

    print(f"{'Name':<24}{'Target':<26}{'Min/Max':<10}{'Current':<10}{'CPU Target'}")
    print("----------------------------------------------------------------------------")
    for item in items:
        meta = item.get("metadata") or {}
        spec = item.get("spec") or {}
        st = item.get("status") or {}
        ref = spec.get("scaleTargetRef") or {}
        target = f"{ref.get('kind', '')}/{ref.get('name', '')}"
        bounds = f"{spec.get('minReplicas', 1)}/{spec.get('maxReplicas', 1)}"
        cur = str(st.get("currentReplicas", 0))
        metrics = spec.get("metrics") or []
        cpu = "-"
        if metrics:
            cpu = f"{((metrics[0].get('resource') or {}).get('target') or {}).get('averageUtilization', '-')}%"
        print(f"{meta.get('name', ''):<24}{target:<26}{bounds:<10}{cur:<10}{cpu}")
    print("")


def autoscale_delete(name: str) -> None:
    context, namespace = get_kube_target()
    hpa_name = name if name.startswith("raios-hpa-") else f"raios-hpa-{name}"
    res = run_kubectl(
        "delete",
        "hpa",
        hpa_name,
        "-n",
        namespace,
        "--ignore-not-found=true",
        context=context,
    )
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)
    print(f"[RAIOS] Removed autoscaling policy '{hpa_name}'.")
