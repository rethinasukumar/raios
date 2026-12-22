import json
import re
from typing import Any
import typer
import yaml

from raioscli.control.region import get_kube_namespaces
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    namespace_exists,
    run_kubectl,
)


_ID_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def _validate_id(val: str, label: str) -> str:
    if not val or len(val) > 40 or not _ID_RE.match(val):
        print(f"[RAIOS] Invalid {label} '{val}'. Use lowercase letters, numbers, and hyphens.")
        raise typer.Exit(code=1)
    return val


def sg_rule_name(source: str, target: str, port: int) -> str:
    base = f"raios-sg-{source}-to-{target}-{port}"
    return base[:63].rstrip("-")


def build_sg_allow_manifest(
    *,
    source: str,
    target: str,
    port: int,
    namespace: str,
    protocol: str = "TCP",
) -> str:
    """
    Build an AWS Security Group-style Kubernetes NetworkPolicy allowing inbound
    traffic on a specific TCP/UDP port from `app=<source>` to `app=<target>`.
    """
    name = sg_rule_name(source, target, port)
    labels = {
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "security-group",
        "raios.io/sg-source": source,
        "raios.io/sg-target": target,
        "raios.io/sg-port": str(port),
    }
    doc = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": labels,
        },
        "spec": {
            "podSelector": {"matchLabels": {"app": target}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [{"podSelector": {"matchLabels": {"app": source}}}],
                    "ports": [{"protocol": protocol.upper(), "port": int(port)}],
                }
            ],
        },
    }
    return yaml.safe_dump(doc, sort_keys=False)


def sg_allow(
    source: str,
    target: str,
    *,
    port: int,
    namespace: str = "raios-workloads",
    protocol: str = "TCP",
) -> dict[str, Any]:
    _validate_id(source, "source workload")
    _validate_id(target, "target workload")
    if port < 1 or port > 65535:
        print("[RAIOS] Port must be between 1 and 65535.")
        raise typer.Exit(code=1)

    context, _, _ = get_kube_namespaces()
    manifest = build_sg_allow_manifest(
        source=source,
        target=target,
        port=port,
        namespace=namespace,
        protocol=protocol,
    )
    res = apply_manifest_yaml(manifest, namespace=namespace, context=context)
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    rule_name = sg_rule_name(source, target, port)
    print(f"[RAIOS] Security Group rule created: {rule_name} ({source} -> {target}:{port}/{protocol.upper()} in {namespace})")
    return {
        "name": rule_name,
        "namespace": namespace,
        "source": source,
        "target": target,
        "port": port,
        "protocol": protocol.upper(),
    }


def sg_delete(name: str, *, namespace: str = "raios-workloads") -> None:
    _validate_id(name, "security group rule")
    context, _, _ = get_kube_namespaces()
    res = run_kubectl(
        "delete",
        "networkpolicy",
        name,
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
    print(f"[RAIOS] Deleted Security Group rule '{name}' from '{namespace}'.")


def _summarize_netpol(item: dict[str, Any]) -> dict[str, Any]:
    meta = item.get("metadata") or {}
    spec = item.get("spec") or {}
    labels = meta.get("labels") or {}
    pod_sel = (spec.get("podSelector") or {}).get("matchLabels") or {}
    target = labels.get("raios.io/sg-target") or (
        ", ".join(f"{k}={v}" for k, v in pod_sel.items()) if pod_sel else "All pods"
    )

    ingress_rules = spec.get("ingress")
    if not ingress_rules:
        source = "DENY ALL"
        ports = "Blocked"
        action = "DENY"
    else:
        action = "ALLOW"
        if labels.get("raios.io/sg-source"):
            source = f"app={labels['raios.io/sg-source']}"
        else:
            from_parts = []
            for rule in ingress_rules:
                for peer in rule.get("from") or []:
                    ns_sel = (peer.get("namespaceSelector") or {}).get("matchLabels") or {}
                    p_sel = (peer.get("podSelector") or {}).get("matchLabels") or {}
                    if ns_sel and p_sel:
                        from_parts.append(f"{list(ns_sel.values())[0]}/{list(p_sel.values())[0]}")
                    elif p_sel:
                        from_parts.append(",".join(f"{k}={v}" for k, v in p_sel.items()))
                    else:
                        from_parts.append("Same VPC")
            source = ", ".join(dict.fromkeys(from_parts)) or "Any"

        port_parts = []
        for rule in ingress_rules:
            for p in rule.get("ports") or []:
                port_parts.append(f"{p.get('protocol', 'TCP')} {p.get('port')}")
        ports = ", ".join(dict.fromkeys(port_parts)) if port_parts else "All ports"

    return {
        "name": meta.get("name", ""),
        "namespace": meta.get("namespace", ""),
        "action": action,
        "source": source,
        "target": target,
        "ports": ports,
    }


def list_vpc_and_security_groups() -> dict[str, Any]:
    """
    Collect RAIOS VPC-style namespaces (default + dev/prod + any custom
    Landing Zone VPCs) and Kubernetes NetworkPolicy Security Groups.
    """
    context, system_ns, workloads_ns = get_kube_namespaces()
    custom_vpcs: list[str] = []
    ns_res = run_kubectl(
        "get",
        "namespaces",
        "-l",
        "raios.io/resource-type=landing-zone",
        "-o",
        "json",
        context=context,
        timeout=5,
    )
    if ns_res.returncode == 0 and ns_res.stdout.strip():
        try:
            for item in json.loads(ns_res.stdout).get("items") or []:
                n = (item.get("metadata") or {}).get("name")
                if n:
                    custom_vpcs.append(n)
        except json.JSONDecodeError:
            pass

    candidates = list(dict.fromkeys([workloads_ns, system_ns, "raios-dev", "raios-prod", *sorted(custom_vpcs)]))

    vpcs: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []

    for ns in candidates:
        if not namespace_exists(namespace=ns, context=context):
            continue

        np_res = run_kubectl("get", "networkpolicy", "-n", ns, "-o", "json", context=context)
        np_items = []
        if np_res.returncode == 0 and np_res.stdout.strip():
            try:
                np_items = json.loads(np_res.stdout).get("items") or []
            except json.JSONDecodeError:
                np_items = []

        pod_res = run_kubectl("get", "pods", "-n", ns, "-o", "json", context=context)
        pod_count = 0
        if pod_res.returncode == 0 and pod_res.stdout.strip():
            try:
                pod_count = len(json.loads(pod_res.stdout).get("items") or [])
            except json.JSONDecodeError:
                pod_count = 0

        ns_rules = [_summarize_netpol(i) for i in np_items]
        rules.extend(ns_rules)
        has_default_deny = any(r["action"] == "DENY" for r in ns_rules)

        if ns in ("raios-dev", "raios-prod"):
            vpc_type = "Landing Zone"
        elif ns == system_ns:
            vpc_type = "System"
        elif ns == workloads_ns:
            vpc_type = "Default"
        else:
            vpc_type = "Custom VPC"

        vpcs.append(
            {
                "name": ns,
                "type": vpc_type,
                "isolation": "Default-Deny" if has_default_deny else "Open (Default)",
                "pods": pod_count,
                "security_groups": len(ns_rules),
                "deletable": ns not in (workloads_ns, system_ns),
            }
        )

    return {"vpcs": vpcs, "security_groups": rules}


def sg_list() -> None:
    data = list_vpc_and_security_groups()
    print("\nRAIOS VPCs (ISOLATED ENVIRONMENTS)")
    print("----------------------------------------------------------------------------")
    print(f"{'VPC / Namespace':<20}{'Type':<16}{'Isolation':<18}{'Pods':<8}{'SG Rules'}")
    print("----------------------------------------------------------------------------")
    for v in data["vpcs"]:
        print(f"{v['name']:<20}{v['type']:<16}{v['isolation']:<18}{v['pods']:<8}{v['security_groups']}")

    print("\nRAIOS SECURITY GROUPS (NETWORK POLICIES)")
    print("----------------------------------------------------------------------------")
    if not data["security_groups"]:
        print("No Security Group rules found. Deploy Landing Zone or run: raios sg allow <src> <dst> --port 5432\n")
        return
    print(f"{'VPC':<16}{'Rule Name':<32}{'Action':<8}{'Source -> Target (Ports)'}")
    print("----------------------------------------------------------------------------")
    for r in data["security_groups"]:
        print(f"{r['namespace']:<16}{r['name']:<32}{r['action']:<8}{r['source']} -> {r['target']} ({r['ports']})")
    print("")
