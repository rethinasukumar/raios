from typing import Any, Optional
import typer

from raioscli.control.ai import (
    DEFAULT_DMR_MODEL,
    dmr_available,
    dmr_list_model_names,
    post_dmr_chat,
)
from raioscli.control.region import get_kube_namespaces
from raioscli.control.visibility import (
    _load_json,
    _match_pods_for_workload,
    _pod_summary,
    fetch_workload_logs,
)
from raioscli.providers.kubernetes import run_kubectl


DEFAULT_DIAGNOSE_MODEL = DEFAULT_DMR_MODEL


def _deterministic_findings(
    name: str,
    pods: list[dict[str, Any]],
    warnings: list[dict[str, str]],
) -> tuple[str, list[str], list[str]]:
    """
    Analyze Kubernetes pod summaries and warning events deterministically.
    Returns (health_status, findings, suggested_commands).
    """
    findings: list[str] = []
    suggestions: list[str] = []

    if not pods:
        return (
            "Missing",
            [f"No pods found matching workload '{name}'."],
            [f"raios compute list", f"raios app deploy {name}"],
        )

    unhealthy = False
    for p in pods:
        issues = p["issues"]
        if p["phase"] != "Running" or p["ready"].startswith("0/"):
            unhealthy = True
            findings.append(
                f"Pod {p['name']} is {p['phase']} (ready={p['ready']}, restarts={p['restarts']}): {issues}"
            )
        elif p["restarts"] > 0:
            unhealthy = True
            findings.append(f"Pod {p['name']} is Running but has restarted {p['restarts']} time(s).")

        lower_issues = issues.lower()
        if "imagepullbackoff" in lower_issues or "errimagepull" in lower_issues:
            suggestions.append(f"Check container image tag/registry access: raios workload events {name}")
        if "oomkilled" in lower_issues:
            suggestions.append(f"Pod hit memory limit (OOMKilled); increase memory limit or Docker Desktop RAM.")
        if "crashloopbackoff" in lower_issues:
            suggestions.append(f"Inspect crash traceback: raios logs {name} --tail 60")
        if "unschedulable" in lower_issues or "failedscheduling" in lower_issues:
            suggestions.append("Cluster resources insufficient; check 'raios node status' and Docker Desktop Resources.")

    active_pod_names = {p["name"] for p in pods}
    all_pods_healthy = not unhealthy

    for w in warnings[-5:]:
        # Ignore stale warning events from deleted/replaced pods after a rollout restart
        if w.get("kind") == "Pod" and w["object"] not in active_pod_names:
            continue
        msg_lower = w["message"].lower()
        # Ignore transient startup/readiness probe warnings once all active pods are Running and Ready
        if all_pods_healthy and (
            "startup probe failed" in msg_lower
            or "readiness probe failed" in msg_lower
        ):
            continue
        unhealthy = True
        findings.append(f"Event [{w['reason']}] on {w['object']}: {w['message']}")

    if not findings:
        findings.append(f"All {len(pods)} pod(s) for '{name}' are Running and Ready with 0 restarts.")
        return "Healthy", findings, []

    if not suggestions:
        suggestions.append(f"raios logs {name} --tail 50")
        suggestions.append(f"raios workload events {name}")

    # Deduplicate while preserving order
    unique_suggestions = list(dict.fromkeys(suggestions))
    return ("Degraded" if unhealthy else "Healthy"), findings, unique_suggestions


def _collect_warning_events(name: str, *, context: str, namespaces: list[str]) -> list[dict[str, str]]:
    prefixes = (
        name,
        f"raios-db-{name}",
        f"raios-docdb-{name}",
        f"raios-queue-{name}",
        f"raios-job-{name}",
        f"raios-{name}",
    )
    warnings: list[dict[str, str]] = []
    for ns in namespaces:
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
            if ev.get("type") != "Warning":
                continue
            involved = ev.get("involvedObject") or {}
            obj = involved.get("name", "")
            if any(obj == p or obj.startswith(f"{p}-") for p in prefixes):
                warnings.append(
                    {
                        "reason": ev.get("reason", "Warning"),
                        "kind": involved.get("kind", ""),
                        "object": obj,
                        "message": (ev.get("message") or "").replace("\n", " "),
                    }
                )
    return warnings


def _summarize_with_local_ai(
    *,
    name: str,
    health: str,
    findings: list[str],
    log_tail: str,
    model: Optional[str],
    context: str,
    workloads_ns: str,
) -> Optional[str]:
    if not dmr_available():
        return None

    cached = dmr_list_model_names()
    chosen_model = model or (
        DEFAULT_DIAGNOSE_MODEL if DEFAULT_DIAGNOSE_MODEL in cached else (cached[0] if cached else None)
    )
    if not chosen_model:
        return None

    trimmed_logs = "\n".join(log_tail.splitlines()[-20:]) if log_tail else "(no logs)"
    prompt = (
        f"You are a Kubernetes SRE assistant. Given ONLY the facts below for workload '{name}' "
        f"(status: {health}), write a concise 2-sentence operational summary of what is happening "
        f"and the single best next step. Do not invent facts.\n\n"
        f"Findings:\n- " + "\n- ".join(findings) + "\n\n"
        f"Recent Logs:\n{trimmed_logs}\n\nSummary:"
    )

    try:
        return post_dmr_chat(
            chosen_model,
            prompt,
            timeout=60,
            max_tokens=80,
            temperature=0.1,
        )
    except Exception:
        return None


def build_diagnosis_report(
    name: str,
    *,
    use_ai: bool = True,
    model: Optional[str] = None,
) -> dict[str, Any]:
    context, system_ns, workloads_ns = get_kube_namespaces()
    namespaces = list(dict.fromkeys([workloads_ns, system_ns]))

    matched_pods: list[dict[str, Any]] = []
    for ns in namespaces:
        res = run_kubectl("get", "pods", "-n", ns, "-o", "json", context=context)
        items = _load_json(res).get("items") or []
        matched_pods.extend(_match_pods_for_workload(items, name))

    summaries = [_pod_summary(p) for p in matched_pods]
    warnings = _collect_warning_events(name, context=context, namespaces=namespaces)
    health, findings, suggestions = _deterministic_findings(name, summaries, warnings)

    ok_logs, _, log_text = fetch_workload_logs(name, tail=25)
    log_tail = log_text if ok_logs else ""

    ai_summary = None
    if use_ai and matched_pods and health != "Healthy":
        ai_summary = _summarize_with_local_ai(
            name=name,
            health=health,
            findings=findings,
            log_tail=log_tail,
            model=model,
            context=context,
            workloads_ns=workloads_ns,
        )

    return {
        "workload": name,
        "health": health,
        "pods": summaries,
        "findings": findings,
        "suggestions": suggestions,
        "ai_summary": ai_summary,
    }


def diagnose_workload(
    name: str,
    *,
    use_ai: bool = True,
    model: Optional[str] = None,
) -> None:
    report = build_diagnosis_report(name, use_ai=use_ai, model=model)

    print()
    print(f"RAIOS DIAGNOSIS ({name})")
    print("-" * 72)
    print(f"Health : {report['health']}")
    print()
    print("Deterministic Findings:")
    for item in report["findings"]:
        print(f"  - {item}")

    if report["suggestions"]:
        print()
        print("Recommended Next Steps:")
        for step in report["suggestions"]:
            print(f"  -> {step}")

    if report["ai_summary"]:
        print()
        print("AI Operational Summary (RAIOS Intelligence):")
        print(f"  {report['ai_summary']}")
    elif use_ai and report["health"] != "Healthy":
        print()
        print("[RAIOS] AI summary skipped (enable Docker Model Runner with 'raios ai enable' + 'raios ai pull ai/smollm2').")

    print()
    if report["health"] == "Missing":
        raise typer.Exit(code=1)
