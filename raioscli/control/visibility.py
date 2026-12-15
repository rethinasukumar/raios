import json
from typing import Any, Optional
import typer

from raioscli.control.app import _resolve_deployment_name
from raioscli.control.region import get_kube_namespaces
from raioscli.providers.kubernetes import run_kubectl


def _load_json(result) -> dict[str, Any]:
    if result.returncode != 0 or not result.stdout.strip():
        return {}
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return {}


def _pod_summary(pod: dict[str, Any]) -> dict[str, Any]:
    meta = pod.get("metadata") or {}
    spec = pod.get("spec") or {}
    status = pod.get("status") or {}

    container_statuses = status.get("containerStatuses") or []
    ready_count = sum(1 for cs in container_statuses if cs.get("ready"))
    total_count = len(spec.get("containers") or []) or len(container_statuses)
    restarts = sum(int(cs.get("restartCount", 0)) for cs in container_statuses)

    reasons: list[str] = []
    for cs in container_statuses:
        state = cs.get("state") or {}
        if "waiting" in state and state["waiting"].get("reason"):
            reasons.append(f"{cs.get('name')}:{state['waiting']['reason']}")
        elif "terminated" in state and state["terminated"].get("reason"):
            if state["terminated"].get("exitCode", 0) != 0:
                reasons.append(f"{cs.get('name')}:{state['terminated']['reason']}")

    for cond in status.get("conditions") or []:
        if cond.get("status") == "False" and cond.get("reason"):
            msg = cond.get("message") or ""
            reasons.append(f"{cond['reason']}" + (f" ({msg[:60]})" if msg else ""))

    cpu_req = []
    mem_req = []
    for c in spec.get("containers") or []:
        req = (c.get("resources") or {}).get("requests") or {}
        if req.get("cpu"):
            cpu_req.append(str(req["cpu"]))
        if req.get("memory"):
            mem_req.append(str(req["memory"]))

    return {
        "name": meta.get("name", "unknown"),
        "namespace": meta.get("namespace", ""),
        "node": spec.get("nodeName") or "Unscheduled",
        "phase": status.get("phase", "Unknown"),
        "ready": f"{ready_count}/{total_count}",
        "restarts": restarts,
        "ip": status.get("podIP") or "-",
        "cpu_req": ",".join(cpu_req) or "-",
        "mem_req": ",".join(mem_req) or "-",
        "issues": "; ".join(reasons) if reasons else "None",
    }


def _match_pods_for_workload(pods: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    resolved = _resolve_deployment_name(name)
    candidates = {
        name,
        resolved,
        f"raios-db-{name}",
        f"raios-docdb-{name}",
        f"raios-queue-{name}",
        f"raios-job-{name}",
        f"raios-{name}",
        f"raios-floci-{name}",
    }

    matched: list[dict[str, Any]] = []
    for pod in pods:
        meta = pod.get("metadata") or {}
        labels = meta.get("labels") or {}
        pod_name = meta.get("name", "")
        if (
            labels.get("app") in candidates
            or labels.get("raios.io/database") == name
            or labels.get("raios.io/docdb") == name
            or labels.get("raios.io/queue") == name
            or labels.get("raios.io/job") == name
            or labels.get("raios.io/bundle") == name
            or any(pod_name.startswith(f"{c}-") or pod_name == c for c in candidates)
        ):
            matched.append(pod)
    return matched


def compute_list() -> None:
    """
    Display unified RAIOS workload inventory (Deployments, StatefulSets, Jobs, CronJobs)
    across raios-workloads and raios-system.
    """
    context, system_ns, workloads_ns = get_kube_namespaces()
    namespaces = list(dict.fromkeys([workloads_ns, system_ns]))

    rows: list[tuple[str, str, str, str, str]] = []
    for ns in namespaces:
        for kind, label_name in (
            ("deployments", "Application"),
            ("statefulsets", "StatefulService"),
            ("jobs", "Job"),
            ("cronjobs", "CronJob"),
        ):
            res = run_kubectl(
                "get",
                kind,
                "-n",
                ns,
                "-l",
                "app.kubernetes.io/managed-by=raios",
                "-o",
                "json",
                context=context,
            )
            items = _load_json(res).get("items") or []
            for item in items:
                meta = item.get("metadata") or {}
                spec = item.get("spec") or {}
                status = item.get("status") or {}
                labels = meta.get("labels") or {}
                res_type = labels.get("raios.io/resource-type") or label_name

                if kind in ("deployments", "statefulsets"):
                    desired = spec.get("replicas", 1)
                    ready = status.get("readyReplicas", 0)
                    readiness = f"{ready}/{desired}"
                    state = "Ready" if ready == desired and desired > 0 else "Degraded"
                elif kind == "jobs":
                    succeeded = status.get("succeeded", 0)
                    failed = status.get("failed", 0)
                    active = status.get("active", 0)
                    readiness = f"{succeeded} ok / {failed} fail"
                    state = "Running" if active else ("Succeeded" if succeeded else "Failed")
                else:
                    readiness = spec.get("schedule", "-")
                    state = "Scheduled"

                rows.append((ns, res_type, meta.get("name", ""), readiness, state))

    print()
    print("RAIOS COMPUTE INVENTORY")
    print("-" * 78)
    if not rows:
        print("No RAIOS-managed workloads found.")
        print()
        return

    print(f"{'Namespace':<18}{'Type':<16}{'Name':<24}{'Ready/Sched':<14}{'State'}")
    print("-" * 78)
    for ns, rtype, name, readiness, state in rows:
        print(f"{ns:<18}{rtype:<16}{name:<24}{readiness:<14}{state}")
    print()


def workload_show(name: str) -> None:
    """
    Show pod readiness, node placement, restart counts, resource requests,
    and failure/scheduling reasons for a RAIOS workload.
    """
    context, system_ns, workloads_ns = get_kube_namespaces()
    namespaces = list(dict.fromkeys([workloads_ns, system_ns]))

    matched: list[dict[str, Any]] = []
    for ns in namespaces:
        res = run_kubectl("get", "pods", "-n", ns, "-o", "json", context=context)
        pods = _load_json(res).get("items") or []
        matched.extend(_match_pods_for_workload(pods, name))

    if not matched:
        print(f"[RAIOS] No pods found for workload '{name}'.")
        raise typer.Exit(code=1)

    print()
    print(f"RAIOS WORKLOAD VISIBILITY ({name})")
    print("-" * 92)
    print(
        f"{'Pod':<34}{'Node':<18}{'Phase':<10}{'Ready':<8}{'Restarts':<10}{'CPU/Mem Req'}"
    )
    print("-" * 92)

    summaries = [_pod_summary(p) for p in matched]
    for s in summaries:
        res_req = f"{s['cpu_req']}/{s['mem_req']}"
        print(
            f"{s['name']:<34}{s['node']:<18}{s['phase']:<10}"
            f"{s['ready']:<8}{s['restarts']:<10}{res_req}"
        )
        if s["issues"] != "None":
            print(f"  ! Reason: {s['issues']}")

    # Optional live CPU/memory via metrics-server if available
    target_ns = summaries[0]["namespace"]
    top = run_kubectl("top", "pods", "-n", target_ns, "--no-headers", context=context)
    if top.returncode == 0 and top.stdout.strip():
        pod_names = {s["name"] for s in summaries}
        metric_lines = [
            line for line in top.stdout.splitlines() if line.split() and line.split()[0] in pod_names
        ]
        if metric_lines:
            print()
            print("Live Metrics (CPU / Memory):")
            for line in metric_lines:
                print(f"  {line}")

    print()


def workload_events(name: str, *, limit: int = 20) -> None:
    """
    Show recent Kubernetes events related to a RAIOS workload and its pods.
    """
    context, system_ns, workloads_ns = get_kube_namespaces()
    resolved = _resolve_deployment_name(name)
    prefixes = (
        name,
        resolved,
        f"raios-db-{name}",
        f"raios-queue-{name}",
        f"raios-job-{name}",
    )

    events: list[dict[str, Any]] = []
    for ns in list(dict.fromkeys([workloads_ns, system_ns])):
        res = run_kubectl(
            "get",
            "events",
            "-n",
            ns,
            "--sort-by=.lastTimestamp",
            "-o",
            "json",
            context=context,
        )
        for ev in _load_json(res).get("items") or []:
            obj_name = (ev.get("involvedObject") or {}).get("name", "")
            if any(obj_name == p or obj_name.startswith(f"{p}-") for p in prefixes):
                events.append(ev)

    print()
    print(f"RAIOS WORKLOAD EVENTS ({name})")
    print("-" * 86)
    if not events:
        print(f"No recent events found for workload '{name}'.")
        print()
        return

    print(f"{'Type':<10}{'Reason':<22}{'Object':<28}{'Message'}")
    print("-" * 86)
    for ev in events[-limit:]:
        ev_type = ev.get("type", "Normal")
        reason = ev.get("reason", "")
        obj = (ev.get("involvedObject") or {}).get("name", "")
        msg = (ev.get("message") or "").replace("\n", " ")
        print(f"{ev_type:<10}{reason:<22}{obj:<28}{msg}")
    print()


def node_workloads(node_name: str) -> None:
    """
    Show all RAIOS-managed pods currently placed on a Kubernetes node.
    """
    context, system_ns, workloads_ns = get_kube_namespaces()
    namespaces = list(dict.fromkeys([workloads_ns, system_ns]))

    pods_on_node: list[dict[str, Any]] = []
    for ns in namespaces:
        res = run_kubectl(
            "get",
            "pods",
            "-n",
            ns,
            "--field-selector",
            f"spec.nodeName={node_name}",
            "-l",
            "app.kubernetes.io/managed-by=raios",
            "-o",
            "json",
            context=context,
        )
        pods_on_node.extend(_load_json(res).get("items") or [])

    print()
    print(f"RAIOS NODE WORKLOADS ({node_name})")
    print("-" * 86)
    if not pods_on_node:
        print(f"No RAIOS-managed pods scheduled on node '{node_name}'.")
        print()
        return

    print(f"{'Namespace':<18}{'Pod':<34}{'Phase':<10}{'Ready':<8}{'Restarts':<10}{'IP'}")
    print("-" * 86)
    for pod in pods_on_node:
        s = _pod_summary(pod)
        print(
            f"{s['namespace']:<18}{s['name']:<34}{s['phase']:<10}"
            f"{s['ready']:<8}{s['restarts']:<10}{s['ip']}"
        )
    print()


def fetch_workload_logs(name: str, *, tail: int = 100) -> tuple[bool, str, str]:
    """
    Fetch recent logs for any RAIOS workload (app, db, queue, job, ai, floci, gcp, azure).
    Returns (ok, pod_label, log_text).
    """
    context, system_ns, workloads_ns = get_kube_namespaces()
    namespaces = list(dict.fromkeys([workloads_ns, system_ns]))

    for ns in namespaces:
        res = run_kubectl("get", "pods", "-n", ns, "-o", "json", context=context)
        pods = _load_json(res).get("items") or []
        matched = _match_pods_for_workload(pods, name)
        if matched:
            pod_name = (matched[0].get("metadata") or {}).get("name", "")
            containers = (matched[0].get("spec") or {}).get("containers") or []
            args = ["logs", pod_name, "-n", ns, f"--tail={tail}"]
            if len(containers) > 1:
                args.extend(["-c", containers[0]["name"]])
            log_res = run_kubectl(*args, context=context)
            if log_res.returncode == 0:
                return True, f"{ns}/{pod_name}", log_res.stdout
            return False, f"{ns}/{pod_name}", log_res.stderr or "Failed to fetch logs"

    return False, name, f"No pods found for workload '{name}'."


def unified_logs(name: str, *, tail: int = 100) -> None:
    """
    Display recent logs for any RAIOS workload (CloudWatch-style unified log lookup).
    """
    ok, target, text = fetch_workload_logs(name, tail=tail)
    if not ok:
        print(f"[RAIOS] {text.strip()}")
        raise typer.Exit(code=1)

    print()
    print(f"RAIOS LOGS ({target})")
    print("-" * 72)
    print(text.strip() if text.strip() else "(no log output)")
    print()
