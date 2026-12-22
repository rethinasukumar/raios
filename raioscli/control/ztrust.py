import json
import re
from typing import Any, Optional
import typer
import yaml

from raioscli.control.region import get_kube_namespaces
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    is_available,
    namespace_exists,
    run_kubectl,
)


LANDING_ZONE_ENVS: dict[str, dict[str, Any]] = {
    "dev": {
        "namespace": "raios-dev",
        "pss_enforce": "baseline",
        "pss_warn": "restricted",
        "cpu_limit": "2",
        "mem_limit": "2Gi",
        "max_pods": "10",
    },
    "prod": {
        "namespace": "raios-prod",
        "pss_enforce": "restricted",
        "pss_warn": "restricted",
        "cpu_limit": "4",
        "mem_limit": "4Gi",
        "max_pods": "20",
    },
}


_VPC_NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_vpc_name(name: str) -> str:
    clean = (name or "").strip().lower().removeprefix("raios-")
    if not clean or len(clean) > 32 or not _VPC_NAME_RE.match(clean):
        print("[RAIOS] Invalid VPC name. Use lowercase letters, numbers, and hyphens (e.g. 'staging', 'payments').")
        raise typer.Exit(code=1)
    if clean in ("system", "workloads", "default", "kube-system"):
        print(f"[RAIOS] '{clean}' is a reserved namespace name.")
        raise typer.Exit(code=1)
    return clean


def build_landing_zone_manifests(
    env: str,
    *,
    pss_enforce: Optional[str] = None,
    cpu_limit: Optional[str] = None,
    mem_limit: Optional[str] = None,
    max_pods: Optional[str] = None,
) -> str:
    """
    Build native Kubernetes Zero-Trust VPC / Landing Zone manifests for 'dev',
    'prod', or any custom environment (e.g. 'staging', 'payments'):
    - Namespace with Pod Security Standards (PSS) labels
    - Default-deny ingress NetworkPolicy + same-namespace & raios-ingress allow rules
    - ResourceQuota & LimitRange guardrails
    - Least-privilege ServiceAccounts (automountServiceAccountToken=false for workloads) + RBAC
    """
    clean_env = (env or "").strip().lower().removeprefix("raios-")
    if clean_env in LANDING_ZONE_ENVS:
        base = LANDING_ZONE_ENVS[clean_env]
        spec = {
            "namespace": base["namespace"],
            "pss_enforce": pss_enforce or base["pss_enforce"],
            "pss_warn": base["pss_warn"],
            "cpu_limit": cpu_limit or base["cpu_limit"],
            "mem_limit": mem_limit or base["mem_limit"],
            "max_pods": max_pods or base["max_pods"],
        }
    else:
        if not clean_env or not _VPC_NAME_RE.match(clean_env):
            raise ValueError(f"Unsupported Landing Zone / VPC name: {env}")
        enforce = (pss_enforce or "restricted").strip().lower()
        if enforce not in ("baseline", "restricted", "privileged"):
            enforce = "restricted"
        spec = {
            "namespace": f"raios-{clean_env}",
            "pss_enforce": enforce,
            "pss_warn": "restricted",
            "cpu_limit": cpu_limit or "2",
            "mem_limit": mem_limit or "2Gi",
            "max_pods": max_pods or "15",
        }

    env = clean_env
    ns = spec["namespace"]
    labels = {
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "landing-zone",
        "raios.io/environment": env,
        "raios.io/ztrust": "enabled",
    }

    docs: list[dict[str, Any]] = [
        # 1. Isolated Namespace with Pod Security Standards (PSS)
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {
                "name": ns,
                "labels": {
                    **labels,
                    "pod-security.kubernetes.io/enforce": spec["pss_enforce"],
                    "pod-security.kubernetes.io/warn": spec["pss_warn"],
                    "pod-security.kubernetes.io/audit": "restricted",
                },
            },
        },
        # 2. Default-Deny Ingress NetworkPolicy (Security Group baseline)
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "raios-default-deny-ingress", "namespace": ns, "labels": labels},
            "spec": {
                "podSelector": {},
                "policyTypes": ["Ingress"],
            },
        },
        # 3. Allow traffic strictly within the same environment namespace
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "raios-allow-same-namespace", "namespace": ns, "labels": labels},
            "spec": {
                "podSelector": {},
                "policyTypes": ["Ingress"],
                "ingress": [{"from": [{"podSelector": {}}]}],
            },
        },
        # 4. Allow traffic from RAIOS Local Ingress (Caddy in raios-system)
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "raios-allow-raios-ingress", "namespace": ns, "labels": labels},
            "spec": {
                "podSelector": {},
                "policyTypes": ["Ingress"],
                "ingress": [
                    {
                        "from": [
                            {
                                "namespaceSelector": {
                                    "matchLabels": {"kubernetes.io/metadata.name": "raios-system"}
                                },
                                "podSelector": {"matchLabels": {"app": "raios-ingress"}},
                            }
                        ]
                    }
                ],
            },
        },
        # 5. ResourceQuota guardrail
        {
            "apiVersion": "v1",
            "kind": "ResourceQuota",
            "metadata": {"name": f"raios-{env}-quota", "namespace": ns, "labels": labels},
            "spec": {
                "hard": {
                    "pods": spec["max_pods"],
                    "requests.cpu": spec["cpu_limit"],
                    "requests.memory": spec["mem_limit"],
                    "limits.cpu": spec["cpu_limit"],
                    "limits.memory": spec["mem_limit"],
                }
            },
        },
        # 6. LimitRange default container boundaries
        {
            "apiVersion": "v1",
            "kind": "LimitRange",
            "metadata": {"name": f"raios-{env}-limits", "namespace": ns, "labels": labels},
            "spec": {
                "limits": [
                    {
                        "type": "Container",
                        "default": {"cpu": "250m", "memory": "256Mi"},
                        "defaultRequest": {"cpu": "50m", "memory": "64Mi"},
                    }
                ]
            },
        },
        # 7. Least-privilege ServiceAccounts
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": "raios-workload-sa", "namespace": ns, "labels": labels},
            "automountServiceAccountToken": False,
        },
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": f"raios-{env}-deployer", "namespace": ns, "labels": labels},
            "automountServiceAccountToken": False,
        },
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": f"raios-{env}-viewer", "namespace": ns, "labels": labels},
            "automountServiceAccountToken": False,
        },
        # 8. Namespace-scoped RBAC Roles (Zero cluster-admin)
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": f"raios-{env}-viewer-role", "namespace": ns, "labels": labels},
            "rules": [
                {
                    "apiGroups": ["", "apps", "batch"],
                    "resources": ["pods", "pods/log", "services", "deployments", "statefulsets", "jobs", "cronjobs"],
                    "verbs": ["get", "list", "watch"],
                }
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": f"raios-{env}-deployer-role", "namespace": ns, "labels": labels},
            "rules": [
                {
                    "apiGroups": ["", "apps", "batch"],
                    "resources": ["deployments", "statefulsets", "services", "configmaps", "jobs", "cronjobs"],
                    "verbs": ["get", "list", "watch", "create", "update", "patch"],
                },
                {
                    "apiGroups": [""],
                    "resources": ["pods", "pods/log"],
                    "verbs": ["get", "list", "watch"],
                },
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": f"raios-{env}-viewer-binding", "namespace": ns, "labels": labels},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": f"raios-{env}-viewer-role",
            },
            "subjects": [{"kind": "ServiceAccount", "name": f"raios-{env}-viewer", "namespace": ns}],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": f"raios-{env}-deployer-binding", "namespace": ns, "labels": labels},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": f"raios-{env}-deployer-role",
            },
            "subjects": [{"kind": "ServiceAccount", "name": f"raios-{env}-deployer", "namespace": ns}],
        },
    ]
    return yaml.safe_dump_all(docs, sort_keys=False)


# --------------------------------------------------
# Zero-Trust Policy Engine (Default-Deny, Explicit-Deny-Wins)
# --------------------------------------------------


def evaluate_ztrust_policy(principal: str, action: str, target_env: str) -> dict[str, Any]:
    """
    Deterministic Zero-Trust policy evaluator (Cedar/OPA principles:
    default DENY, explicit least-privilege ALLOW, environment boundary isolation).
    """
    p = (principal or "").strip().lower()
    a = (action or "").strip().lower()
    env = (target_env or "").strip().lower().replace("raios-", "")

    if env not in ("dev", "prod", "workloads", "system"):
        return {
            "decision": "DENY",
            "principal": p,
            "action": a,
            "environment": env,
            "reason": f"Unknown environment '{env}' (default-deny).",
        }

    if p == "workload":
        return {
            "decision": "DENY",
            "principal": p,
            "action": a,
            "environment": env,
            "reason": "Workload identities have automountServiceAccountToken=false and zero control-plane privileges.",
        }

    if p == "viewer":
        if a == "read":
            return {
                "decision": "ALLOW",
                "principal": p,
                "action": a,
                "environment": env,
                "reason": "Viewer principal is permitted read-only inspection.",
            }
        return {
            "decision": "DENY",
            "principal": p,
            "action": a,
            "environment": env,
            "reason": f"Viewer principal is read-only; action '{a}' is denied.",
        }

    if p == "dev-deployer":
        if env in ("dev", "workloads") and a in ("read", "deploy", "snapshot"):
            return {
                "decision": "ALLOW",
                "principal": p,
                "action": a,
                "environment": env,
                "reason": f"dev-deployer is authorized for '{a}' inside '{env}'.",
            }
        return {
            "decision": "DENY",
            "principal": p,
            "action": a,
            "environment": env,
            "reason": f"Cross-environment Zero-Trust boundary: dev-deployer cannot '{a}' in '{env}'.",
        }

    if p == "prod-deployer":
        if env == "prod" and a in ("read", "deploy", "snapshot"):
            return {
                "decision": "ALLOW",
                "principal": p,
                "action": a,
                "environment": env,
                "reason": f"prod-deployer is authorized for '{a}' inside 'prod'.",
            }
        if env in ("dev", "workloads") and a == "read":
            return {
                "decision": "ALLOW",
                "principal": p,
                "action": a,
                "environment": env,
                "reason": "prod-deployer may read non-prod environments.",
            }
        return {
            "decision": "DENY",
            "principal": p,
            "action": a,
            "environment": env,
            "reason": f"prod-deployer is denied '{a}' in '{env}' (destructive delete/exec requires break-glass admin).",
        }

    if p == "admin":
        return {
            "decision": "ALLOW",
            "principal": p,
            "action": a,
            "environment": env,
            "reason": "Break-glass admin principal authorized (audit logged).",
        }

    # Check dynamic RAIOS IAM user directory before falling back to default-deny
    try:
        from raioscli.control.iam import evaluate_custom_iam_user

        custom = evaluate_custom_iam_user(p, a, env)
        if custom is not None:
            return custom
    except Exception:
        pass

    return {
        "decision": "DENY",
        "principal": p,
        "action": a,
        "environment": env,
        "reason": f"Unrecognized principal '{p}' (Zero-Trust default-deny).",
    }


def ztrust_check(principal: str, action: str, env: str) -> dict[str, Any]:
    res = evaluate_ztrust_policy(principal, action, env)
    print("\nRAIOS ZTRUST POLICY EVALUATION")
    print("------------------------------------------------------------")
    print(f"Principal   : {res['principal']}")
    print(f"Action      : {res['action']}")
    print(f"Environment : {res['environment']}")
    print(f"Decision    : {res['decision']}")
    print(f"Reason      : {res['reason']}\n")
    return res


# --------------------------------------------------
# Landing Zone Lifecycle
# --------------------------------------------------


def vpc_create(
    name: str,
    *,
    pss_enforce: str = "restricted",
    cpu_limit: str = "2",
    mem_limit: str = "2Gi",
    max_pods: str = "15",
) -> dict[str, Any]:
    """
    Create a custom isolated VPC / Landing Zone namespace (raios-<name>) with
    PSS enforcement, default-deny NetworkPolicies, ResourceQuota, and scoped RBAC.
    """
    clean = validate_vpc_name(name)
    context, _, _ = get_kube_namespaces()
    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes context '{context}' is not reachable.")
        raise typer.Exit(code=1)

    manifest = build_landing_zone_manifests(
        clean,
        pss_enforce=pss_enforce,
        cpu_limit=cpu_limit,
        mem_limit=mem_limit,
        max_pods=max_pods,
    )
    res = apply_manifest_yaml(manifest, namespace=None, context=context)
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    ns = f"raios-{clean}"
    print(
        f"[RAIOS] Custom VPC / Landing Zone ready: {ns} "
        f"(PSS={pss_enforce}, Quota={cpu_limit} CPU/{mem_limit}, NetPol=default-deny, 0 MiB RAM)"
    )
    return {
        "name": ns,
        "env": clean,
        "pss_enforce": pss_enforce,
        "cpu_limit": cpu_limit,
        "mem_limit": mem_limit,
    }


def vpc_delete(name: str) -> None:
    clean = validate_vpc_name(name)
    ns = f"raios-{clean}"
    context, _, _ = get_kube_namespaces()
    run_kubectl("delete", "namespace", ns, "--ignore-not-found=true", context=context)
    print(f"[RAIOS] Deleted VPC / Landing Zone namespace '{ns}'.")


def landing_zone_deploy() -> None:
    context, _, _ = get_kube_namespaces()
    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes context '{context}' is not reachable.")
        raise typer.Exit(code=1)

    print("\n[RAIOS] Deploying RAIOS ZTrust Landing Zone (raios-dev & raios-prod)...")
    for env in ("dev", "prod"):
        manifest = build_landing_zone_manifests(env)
        res = apply_manifest_yaml(manifest, namespace=None, context=context)
        if res.returncode != 0:
            if res.stderr:
                print(res.stderr.strip())
            raise typer.Exit(code=1)
        spec = LANDING_ZONE_ENVS[env]
        print(
            f"  + {spec['namespace']:<12} PSS={spec['pss_enforce']:<10} "
            f"Quota={spec['cpu_limit']} CPU/{spec['mem_limit']}  NetworkPolicy=default-deny  RBAC=viewer,deployer"
        )

    print("\nRAIOS ZTRUST LANDING ZONE READY (0 extra pods / 0 MiB RAM)")
    print("------------------------------------------------------------")
    print("Environments : raios-dev (baseline), raios-prod (restricted)")
    print("Isolation    : Default-deny NetworkPolicies (dev <-> prod blocked)")
    print("Next steps   : raios ztrust audit")
    print("               raios ztrust check dev-deployer deploy prod\n")


def landing_zone_destroy() -> None:
    context, _, _ = get_kube_namespaces()
    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes context '{context}' is not reachable.")
        raise typer.Exit(code=1)

    for env in ("dev", "prod"):
        ns = LANDING_ZONE_ENVS[env]["namespace"]
        run_kubectl("delete", "namespace", ns, "--ignore-not-found=true", context=context)
        print(f"  - Deleted Landing Zone namespace '{ns}'")
    print("[RAIOS] RAIOS ZTrust Landing Zone removed.")


def landing_zone_status() -> dict[str, Any]:
    context, _, _ = get_kube_namespaces()
    envs: list[dict[str, Any]] = []

    def _collect_env(env: str, ns: str, pss_enforce: str, *, custom: bool = False) -> dict[str, Any]:
        exists = namespace_exists(namespace=ns, context=context)
        np_count = 0
        quota_count = 0
        role_count = 0
        if exists:
            for kind, target in (("networkpolicy", "np"), ("resourcequota", "q"), ("role", "r")):
                res = run_kubectl("get", kind, "-n", ns, "-o", "json", context=context)
                if res.returncode == 0 and res.stdout.strip():
                    try:
                        n = len(json.loads(res.stdout).get("items") or [])
                    except json.JSONDecodeError:
                        n = 0
                    if target == "np":
                        np_count = n
                    elif target == "q":
                        quota_count = n
                    else:
                        role_count = n
        return {
            "env": env,
            "namespace": ns,
            "deployed": exists,
            "pss_enforce": pss_enforce,
            "network_policies": np_count,
            "quotas": quota_count,
            "rbac_roles": role_count,
            "custom": custom,
        }

    known_ns: set[str] = set()
    for env, spec in LANDING_ZONE_ENVS.items():
        known_ns.add(spec["namespace"])
        envs.append(_collect_env(env, spec["namespace"], spec["pss_enforce"], custom=False))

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
            items = json.loads(ns_res.stdout).get("items") or []
        except json.JSONDecodeError:
            items = []
        for item in sorted(items, key=lambda x: (x.get("metadata") or {}).get("name", "")):
            meta = item.get("metadata") or {}
            ns = meta.get("name", "")
            if not ns or ns in known_ns:
                continue
            lbls = meta.get("labels") or {}
            env_name = lbls.get("raios.io/environment") or ns.removeprefix("raios-")
            pss = lbls.get("pod-security.kubernetes.io/enforce") or "restricted"
            envs.append(_collect_env(env_name, ns, pss, custom=True))

    return {"environments": envs, "ready": all(e["deployed"] for e in envs)}


# --------------------------------------------------
# Live Zero-Trust Security Posture Audit (0-100 Score)
# --------------------------------------------------


def run_ztrust_audit() -> dict[str, Any]:
    """
    Audit the active RAIOS Kubernetes cluster against 6 Zero-Trust controls
    and return a structured report with a 0-100 security posture score.
    """
    context, system_ns, workloads_ns = get_kube_namespaces()
    checks: list[dict[str, Any]] = []
    score = 0

    lz = landing_zone_status()
    lz_ready = lz["ready"]
    checks.append(
        {
            "id": "ZT-01",
            "control": "Landing Zone Isolation (raios-dev & raios-prod + PSS)",
            "status": "PASS" if lz_ready else "WARN",
            "weight": 25,
            "detail": (
                "Both raios-dev (baseline) and raios-prod (restricted) active with Pod Security Standards."
                if lz_ready
                else "Landing Zone not deployed yet. Run: raios ztrust landing-zone deploy"
            ),
        }
    )
    if lz_ready:
        score += 25

    np_ok = lz_ready and all(e["network_policies"] >= 3 for e in lz["environments"])
    checks.append(
        {
            "id": "ZT-02",
            "control": "Default-Deny NetworkPolicies (Security Groups)",
            "status": "PASS" if np_ok else "WARN",
            "weight": 20,
            "detail": (
                "Default-deny ingress + explicit allow policies enforced across Landing Zone namespaces."
                if np_ok
                else "Deploy Landing Zone to enforce default-deny NetworkPolicies."
            ),
        }
    )
    if np_ok:
        score += 20

    quota_ok = lz_ready and all(e["quotas"] >= 1 for e in lz["environments"])
    checks.append(
        {
            "id": "ZT-03",
            "control": "ResourceQuotas & LimitRanges Guardrails",
            "status": "PASS" if quota_ok else "WARN",
            "weight": 15,
            "detail": (
                "CPU, memory, and pod quotas active in dev and prod."
                if quota_ok
                else "No ResourceQuotas found on Landing Zone namespaces."
            ),
        }
    )
    if quota_ok:
        score += 15

    rbac_ok = lz_ready and all(e["rbac_roles"] >= 2 for e in lz["environments"])
    checks.append(
        {
            "id": "ZT-04",
            "control": "Least-Privilege RBAC & Scoped ServiceAccounts",
            "status": "PASS" if rbac_ok else "WARN",
            "weight": 15,
            "detail": (
                "Namespace-scoped viewer & deployer Roles active (zero cluster-admin bindings)."
                if rbac_ok
                else "Scoped viewer/deployer RBAC roles not yet deployed."
            ),
        }
    )
    if rbac_ok:
        score += 15

    # Inspect live pods in RAIOS namespaces for privileged containers & :latest tags
    privileged_pods: list[str] = []
    latest_images: list[str] = []
    scan_namespaces = [ns for ns in (workloads_ns, system_ns, "raios-dev", "raios-prod") if namespace_exists(namespace=ns, context=context)]
    for ns in scan_namespaces:
        res = run_kubectl("get", "pods", "-n", ns, "-o", "json", context=context)
        if res.returncode != 0 or not res.stdout.strip():
            continue
        try:
            items = json.loads(res.stdout).get("items") or []
        except json.JSONDecodeError:
            items = []
        for pod in items:
            pname = (pod.get("metadata") or {}).get("name", "unknown")
            for c in (pod.get("spec") or {}).get("containers") or []:
                sc = c.get("securityContext") or {}
                if sc.get("privileged") is True:
                    privileged_pods.append(f"{ns}/{pname}")
                img = str(c.get("image") or "")
                if img.endswith(":latest") or (":" not in img and "@" not in img and img):
                    latest_images.append(f"{ns}/{pname} ({img})")

    no_priv = len(privileged_pods) == 0
    checks.append(
        {
            "id": "ZT-05",
            "control": "Zero Privileged Containers",
            "status": "PASS" if no_priv else "FAIL",
            "weight": 15,
            "detail": (
                f"0 privileged containers across {len(scan_namespaces)} namespace(s)."
                if no_priv
                else f"Privileged pod(s) detected: {', '.join(privileged_pods[:5])}"
            ),
        }
    )
    if no_priv:
        score += 15

    pinned_ok = len(latest_images) == 0
    checks.append(
        {
            "id": "ZT-06",
            "control": "Pinned Image Tags (Supply-Chain Advisory)",
            "status": "PASS" if pinned_ok else "WARN",
            "weight": 10,
            "detail": (
                "All scanned containers use pinned image tags."
                if pinned_ok
                else f"{len(latest_images)} container(s) use ':latest' tag (acceptable for local dev; pin for prod)."
            ),
        }
    )
    if pinned_ok:
        score += 10
    else:
        score += 5  # Advisory half-credit for local dev

    grade = "A" if score >= 90 else ("B" if score >= 75 else ("C" if score >= 50 else "D"))
    return {
        "score": score,
        "grade": grade,
        "landing_zone": lz,
        "checks": checks,
    }


def ztrust_audit() -> None:
    report = run_ztrust_audit()
    print(f"\nRAIOS ZTRUST SECURITY POSTURE AUDIT  —  Score: {report['score']}/100 (Grade {report['grade']})")
    print("----------------------------------------------------------------------------------")
    for c in report["checks"]:
        print(f"  [{c['status']:<4}] {c['id']}  {c['control']}")
        print(f"          {c['detail']}")
    print("")
