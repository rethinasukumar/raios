from collections import deque
from datetime import datetime, timezone
from threading import RLock
from typing import Any
import typer
import yaml

from raioscli.control.region import get_kube_namespaces
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    run_kubectl,
    wait_for_rollout,
)


METRICS_SERVER_IMAGE = "registry.k8s.io/metrics-server/metrics-server:v0.7.2"
METRICS_NAMESPACE = "kube-system"
METRICS_DEPLOYMENT = "metrics-server"

_history_lock = RLock()
_metrics_history: deque[dict[str, Any]] = deque(maxlen=60)


def parse_cpu_millicores(raw: str) -> int:
    """Parse Kubernetes CPU string (e.g. '125m', '2', '500000n') into millicores."""
    val = (raw or "").strip()
    if not val or val == "<unknown>":
        return 0
    try:
        if val.endswith("n"):
            return max(0, int(int(val[:-1]) / 1_000_000))
        if val.endswith("u"):
            return max(0, int(int(val[:-1]) / 1_000))
        if val.endswith("m"):
            return max(0, int(val[:-1]))
        return max(0, int(float(val) * 1000))
    except ValueError:
        return 0


def parse_memory_mib(raw: str) -> int:
    """Parse Kubernetes memory string (e.g. '256Mi', '1Gi', '512Ki') into MiB."""
    val = (raw or "").strip()
    if not val or val == "<unknown>":
        return 0
    try:
        if val.endswith("Gi"):
            return max(0, int(float(val[:-2]) * 1024))
        if val.endswith("Mi"):
            return max(0, int(float(val[:-2])))
        if val.endswith("Ki"):
            return max(0, int(float(val[:-2]) / 1024))
        if val.endswith("G"):
            return max(0, int(float(val[:-1]) * 1000))
        if val.endswith("M"):
            return max(0, int(float(val[:-1])))
        if val.endswith("K"):
            return max(0, int(float(val[:-1]) / 1024))
        return max(0, int(int(val) / (1024 * 1024)))
    except ValueError:
        return 0


def parse_percent(raw: str) -> int:
    val = (raw or "").strip().rstrip("%")
    try:
        return max(0, int(val))
    except ValueError:
        return 0


def build_metrics_server_manifests(image: str = METRICS_SERVER_IMAGE) -> str:
    """
    Build minimal, Docker Desktop / Kind-compatible Kubernetes metrics-server
    manifests with --kubelet-insecure-tls and a lean ~30 MiB footprint.
    """
    labels = {
        "k8s-app": "metrics-server",
        "app.kubernetes.io/managed-by": "raios",
    }

    docs: list[dict[str, Any]] = [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": "metrics-server", "namespace": METRICS_NAMESPACE, "labels": labels},
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": "system:aggregated-metrics-reader", "labels": labels},
            "rules": [
                {
                    "apiGroups": ["metrics.k8s.io"],
                    "resources": ["pods", "nodes"],
                    "verbs": ["get", "list", "watch"],
                }
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": "system:metrics-server", "labels": labels},
            "rules": [
                {"apiGroups": [""], "resources": ["nodes/metrics"], "verbs": ["get"]},
                {"apiGroups": [""], "resources": ["pods", "nodes"], "verbs": ["get", "list", "watch"]},
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {
                "name": "metrics-server-auth-reader",
                "namespace": METRICS_NAMESPACE,
                "labels": labels,
            },
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": "extension-apiserver-authentication-reader",
            },
            "subjects": [
                {"kind": "ServiceAccount", "name": "metrics-server", "namespace": METRICS_NAMESPACE}
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": "metrics-server:system:auth-delegator", "labels": labels},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": "system:auth-delegator",
            },
            "subjects": [
                {"kind": "ServiceAccount", "name": "metrics-server", "namespace": METRICS_NAMESPACE}
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": "system:metrics-server", "labels": labels},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": "system:metrics-server",
            },
            "subjects": [
                {"kind": "ServiceAccount", "name": "metrics-server", "namespace": METRICS_NAMESPACE}
            ],
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "metrics-server", "namespace": METRICS_NAMESPACE, "labels": labels},
            "spec": {
                "selector": {"k8s-app": "metrics-server"},
                "ports": [{"name": "https", "port": 443, "protocol": "TCP", "targetPort": "https"}],
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": METRICS_DEPLOYMENT, "namespace": METRICS_NAMESPACE, "labels": labels},
            "spec": {
                "selector": {"matchLabels": {"k8s-app": "metrics-server"}},
                "strategy": {"rollingUpdate": {"maxUnavailable": 0}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "serviceAccountName": "metrics-server",
                        "containers": [
                            {
                                "name": "metrics-server",
                                "image": image,
                                "imagePullPolicy": "IfNotPresent",
                                "args": [
                                    "--cert-dir=/tmp",
                                    "--secure-port=10250",
                                    "--kubelet-preferred-address-types=InternalIP,ExternalIP,Hostname",
                                    "--kubelet-use-node-status-port",
                                    "--metric-resolution=15s",
                                    "--kubelet-insecure-tls",
                                ],
                                "ports": [{"name": "https", "containerPort": 10250, "protocol": "TCP"}],
                                "resources": {
                                    "requests": {"cpu": "25m", "memory": "32Mi"},
                                    "limits": {"cpu": "100m", "memory": "128Mi"},
                                },
                                "readinessProbe": {
                                    "httpGet": {"path": "/readyz", "port": "https", "scheme": "HTTPS"},
                                    "initialDelaySeconds": 5,
                                    "periodSeconds": 10,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "livenessProbe": {
                                    "httpGet": {"path": "/livez", "port": "https", "scheme": "HTTPS"},
                                    "initialDelaySeconds": 20,
                                    "periodSeconds": 15,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "securityContext": {
                                    "allowPrivilegeEscalation": False,
                                    "readOnlyRootFilesystem": True,
                                    "runAsNonRoot": True,
                                    "runAsUser": 1000,
                                },
                                "volumeMounts": [{"name": "tmp-dir", "mountPath": "/tmp"}],
                            }
                        ],
                        "volumes": [{"name": "tmp-dir", "emptyDir": {}}],
                    },
                },
            },
        },
        {
            "apiVersion": "apiregistration.k8s.io/v1",
            "kind": "APIService",
            "metadata": {"name": "v1beta1.metrics.k8s.io", "labels": labels},
            "spec": {
                "service": {"name": "metrics-server", "namespace": METRICS_NAMESPACE},
                "group": "metrics.k8s.io",
                "groupPriorityMinimum": 100,
                "insecureSkipTLSVerify": True,
                "version": "v1beta1",
                "versionPriority": 100,
            },
        },
    ]
    return yaml.safe_dump_all(docs, sort_keys=False)


def metrics_enable(*, wait: bool = True, timeout: str = "120s") -> None:
    context, _, _ = get_kube_namespaces()
    manifest = build_metrics_server_manifests()
    res = apply_manifest_yaml(manifest, namespace=None, context=context)
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    if wait:
        print("[RAIOS] Waiting for metrics-server (kube-system/deployment/metrics-server)...")
        roll = wait_for_rollout(METRICS_DEPLOYMENT, namespace=METRICS_NAMESPACE, context=context, timeout=timeout)
        if roll.stdout:
            print(roll.stdout.strip())
        if roll.returncode != 0:
            if roll.stderr:
                print(roll.stderr.strip())
            raise typer.Exit(code=1)

    print("\nRAIOS METRICS ENABLED (metrics-server)")
    print("--------------------------------------------------")
    print(f"Engine    : {METRICS_SERVER_IMAGE} (~30 MiB RAM)")
    print("Commands  : raios metrics show | raios metrics status")
    print("Console   : http://127.0.0.1:8080/console -> Metrics (CPU/RAM)\n")


def metrics_disable() -> None:
    context, _, _ = get_kube_namespaces()
    manifest = build_metrics_server_manifests()
    res = run_kubectl("delete", "-f", "-", "--ignore-not-found=true", context=context, input_text=manifest)
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0 and res.stderr:
        print(res.stderr.strip())
    print("[RAIOS] Disabled metrics-server.")


def collect_cluster_metrics(*, record: bool = True) -> dict[str, Any]:
    """
    Query Kubernetes metrics-server (`kubectl top nodes` & `kubectl top pods`)
    for RAIOS namespaces and optionally append a sample to the rolling history.
    """
    context, system_ns, workloads_ns = get_kube_namespaces()
    node_res = run_kubectl("top", "nodes", "--no-headers", context=context, timeout=5)
    if node_res.returncode != 0:
        dep_check = run_kubectl("get", "deployment", METRICS_DEPLOYMENT, "-n", METRICS_NAMESPACE, context=context, timeout=5)
        deployed = dep_check.returncode == 0
        return {
            "enabled": deployed,
            "ready": False,
            "state": "Starting" if deployed else "Disabled",
            "message": (
                "metrics-server is starting (first scrape takes ~15-30s)..."
                if deployed
                else (node_res.stderr or "metrics-server not enabled").strip()
            ),
            "nodes": [],
            "pods": [],
            "totals": {"cpu_m": 0, "memory_mi": 0, "node_cpu_pct": 0, "node_mem_pct": 0},
            "history": list(_metrics_history),
        }

    nodes: list[dict[str, Any]] = []
    for line in (node_res.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 5:
            nodes.append(
                {
                    "name": parts[0],
                    "cpu_raw": parts[1],
                    "cpu_m": parse_cpu_millicores(parts[1]),
                    "cpu_pct": parse_percent(parts[2]),
                    "memory_raw": parts[3],
                    "memory_mi": parse_memory_mib(parts[3]),
                    "memory_pct": parse_percent(parts[4]),
                }
            )

    pods: list[dict[str, Any]] = []
    for ns in list(dict.fromkeys([workloads_ns, system_ns])):
        pod_res = run_kubectl("top", "pods", "-n", ns, "--no-headers", context=context, timeout=5)
        if pod_res.returncode != 0:
            continue
        for line in (pod_res.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 3:
                pods.append(
                    {
                        "namespace": ns,
                        "name": parts[0],
                        "cpu_raw": parts[1],
                        "cpu_m": parse_cpu_millicores(parts[1]),
                        "memory_raw": parts[2],
                        "memory_mi": parse_memory_mib(parts[2]),
                    }
                )

    pods.sort(key=lambda p: (p["memory_mi"], p["cpu_m"]), reverse=True)

    total_cpu_m = sum(p["cpu_m"] for p in pods)
    total_mem_mi = sum(p["memory_mi"] for p in pods)
    for p in pods:
        p["cpu_pct"] = round((p["cpu_m"] * 100.0) / total_cpu_m, 1) if total_cpu_m > 0 else 0.0
        p["memory_pct"] = round((p["memory_mi"] * 100.0) / total_mem_mi, 1) if total_mem_mi > 0 else 0.0
    node_cpu_pct = nodes[0]["cpu_pct"] if nodes else 0
    node_mem_pct = nodes[0]["memory_pct"] if nodes else 0

    sample = {
        "ts": datetime.now(timezone.utc).strftime("%H:%M:%S"),
        "cpu_m": total_cpu_m,
        "memory_mi": total_mem_mi,
        "node_cpu_pct": node_cpu_pct,
        "node_mem_pct": node_mem_pct,
    }

    with _history_lock:
        if record:
            _metrics_history.append(sample)
        history = list(_metrics_history)

    return {
        "enabled": True,
        "ready": True,
        "state": "Ready",
        "message": "Ready",
        "nodes": nodes,
        "pods": pods,
        "totals": {
            "cpu_m": total_cpu_m,
            "memory_mi": total_mem_mi,
            "node_cpu_pct": node_cpu_pct,
            "node_mem_pct": node_mem_pct,
        },
        "history": history,
    }


def metrics_status() -> None:
    data = collect_cluster_metrics(record=False)
    print("\nRAIOS METRICS STATUS")
    print("--------------------------------------------------")
    print(f"Engine : {METRICS_SERVER_IMAGE}")
    print(f"State  : {'Ready' if data['ready'] else 'Disabled / Warming Up'}")
    if data["ready"]:
        t = data["totals"]
        print(f"RAIOS Pods CPU : {t['cpu_m']}m")
        print(f"RAIOS Pods RAM : {t['memory_mi']}Mi")
        print(f"Node Util      : CPU {t['node_cpu_pct']}% | RAM {t['node_mem_pct']}%")
    else:
        print("Enable with    : raios metrics enable")
    print("")


def metrics_show() -> None:
    data = collect_cluster_metrics(record=False)
    if not data["ready"]:
        print("[RAIOS] Metrics not available yet. Run 'raios metrics enable' (and wait ~15s for first scrape).")
        raise typer.Exit(code=1)

    print("\nRAIOS CLUSTER NODE METRICS")
    print("------------------------------------------------------------------")
    print(f"{'Node':<28}{'CPU':<12}{'CPU %':<10}{'Memory':<12}{'Mem %'}")
    print("------------------------------------------------------------------")
    for n in data["nodes"]:
        print(f"{n['name']:<28}{n['cpu_raw']:<12}{n['cpu_pct']}%{'':<7}{n['memory_raw']:<12}{n['memory_pct']}%")

    print("\nRAIOS WORKLOAD METRICS (Sorted by RAM)")
    print("------------------------------------------------------------------")
    if not data["pods"]:
        print("No running pods in RAIOS namespaces.\n")
        return

    print(f"{'Namespace':<18}{'Pod':<34}{'CPU':<9}{'CPU %':<9}{'Memory':<10}{'Mem %'}")
    print("----------------------------------------------------------------------------------")
    for p in data["pods"]:
        print(
            f"{p['namespace']:<18}{p['name']:<34}{p['cpu_raw']:<9}"
            f"{str(p.get('cpu_pct', 0)) + '%':<9}{p['memory_raw']:<10}{p.get('memory_pct', 0)}%"
        )
    t = data["totals"]
    print("----------------------------------------------------------------------------------")
    print(f"Total RAIOS Footprint: {t['cpu_m']}m CPU | {t['memory_mi']}Mi RAM\n")
