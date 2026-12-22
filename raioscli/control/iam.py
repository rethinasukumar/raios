from datetime import datetime, timezone
import json
import re
from typing import Any, Optional
import typer
import yaml

from raioscli.control.region import get_kube_namespaces
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    ensure_namespace,
    run_kubectl,
)


IAM_DIRECTORY_CM = "raios-iam-directory"
BUILTIN_ROLES = ("viewer", "deployer", "admin")
VALID_ACTIONS = ("read", "deploy", "snapshot", "delete", "exec")
ENV_TO_NAMESPACE = {
    "dev": "raios-dev",
    "prod": "raios-prod",
    "workloads": "raios-workloads",
}

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": {"read"},
    "deployer": {"read", "deploy", "snapshot"},
    "admin": {"read", "deploy", "snapshot", "delete", "exec"},
}

_USER_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_username(username: str) -> str:
    if not username or len(username) > 32 or not _USER_RE.match(username):
        print(
            "[RAIOS] Invalid IAM username. Use lowercase letters, numbers, "
            "and hyphens (max 32 chars), e.g. 'alice'."
        )
        raise typer.Exit(code=1)
    return username


def load_iam_state(*, system_namespace: str, context: str) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    res = run_kubectl(
        "get",
        "configmap",
        IAM_DIRECTORY_CM,
        "-n",
        system_namespace,
        "-o",
        "json",
        context=context,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return {}, {}
    try:
        cm = json.loads(res.stdout)
        data = cm.get("data") or {}
        users = json.loads(data.get("users.json", "{}"))
        custom_roles = json.loads(data.get("roles.json", "{}"))
        return users, custom_roles
    except Exception:
        return {}, {}


def save_iam_state(
    users: dict[str, dict[str, Any]],
    custom_roles: dict[str, list[str]],
    *,
    system_namespace: str,
    context: str,
) -> None:
    doc = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": IAM_DIRECTORY_CM,
            "namespace": system_namespace,
            "labels": {
                "app.kubernetes.io/managed-by": "raios",
                "raios.io/resource-type": "iam-directory",
            },
        },
        "data": {
            "users.json": json.dumps(users, indent=2, sort_keys=True),
            "roles.json": json.dumps(custom_roles, indent=2, sort_keys=True),
        },
    }
    res = apply_manifest_yaml(yaml.safe_dump(doc, sort_keys=False), namespace=system_namespace, context=context)
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)


def load_iam_directory(*, system_namespace: str, context: str) -> dict[str, dict[str, Any]]:
    users, _ = load_iam_state(system_namespace=system_namespace, context=context)
    return users


def load_custom_roles(*, system_namespace: str, context: str) -> dict[str, list[str]]:
    _, roles = load_iam_state(system_namespace=system_namespace, context=context)
    return roles


def validate_role(role: str, *, custom_roles: Optional[dict[str, list[str]]] = None) -> str:
    r = role.strip().lower()
    available = set(BUILTIN_ROLES) | set((custom_roles or {}).keys())
    if r not in available:
        print(f"[RAIOS] Invalid role '{role}'. Available roles: {', '.join(sorted(available))}.")
        raise typer.Exit(code=1)
    return r


def _role_rules_for_actions(actions: set[str]) -> list[dict[str, Any]]:
    if "delete" in actions and "deploy" in actions and "exec" in actions:
        return [
            {
                "apiGroups": ["", "apps", "batch", "networking.k8s.io"],
                "resources": ["*"],
                "verbs": ["*"],
            }
        ]
    verbs = ["get", "list", "watch"]
    if "deploy" in actions:
        verbs.extend(["create", "update", "patch"])
    if "delete" in actions:
        verbs.append("delete")
    rules: list[dict[str, Any]] = [
        {
            "apiGroups": ["", "apps", "batch"],
            "resources": ["deployments", "statefulsets", "services", "configmaps", "jobs", "cronjobs", "pods", "pods/log"],
            "verbs": verbs,
        }
    ]
    if "exec" in actions:
        rules.append({"apiGroups": [""], "resources": ["pods/exec"], "verbs": ["create"]})
    return rules


def iam_role_create(name: str, *, actions: list[str]) -> dict[str, Any]:
    validate_username(name)
    r = name.strip().lower()
    if r in BUILTIN_ROLES:
        print(f"[RAIOS] '{r}' is a built-in role and cannot be overwritten.")
        raise typer.Exit(code=1)

    cleaned = [a.strip().lower() for a in actions if a.strip()]
    invalid = [a for a in cleaned if a not in VALID_ACTIONS]
    if not cleaned or invalid:
        print(f"[RAIOS] Invalid actions {invalid}. Valid actions: {', '.join(VALID_ACTIONS)}.")
        raise typer.Exit(code=1)

    context, system_ns, _ = get_kube_namespaces()
    users, custom_roles = load_iam_state(system_namespace=system_ns, context=context)
    unique_actions = sorted(set(cleaned))
    custom_roles[r] = unique_actions
    save_iam_state(users, custom_roles, system_namespace=system_ns, context=context)

    print(f"[RAIOS] Custom IAM role created: {r} (actions: {', '.join(unique_actions)})")
    return {"name": r, "builtin": False, "actions": unique_actions}


def iam_role_delete(name: str) -> None:
    r = name.strip().lower()
    if r in BUILTIN_ROLES:
        print(f"[RAIOS] Cannot delete built-in role '{r}'.")
        raise typer.Exit(code=1)
    context, system_ns, _ = get_kube_namespaces()
    users, custom_roles = load_iam_state(system_namespace=system_ns, context=context)
    if r not in custom_roles:
        print(f"[RAIOS] Custom IAM role '{r}' not found.")
        raise typer.Exit(code=1)
    del custom_roles[r]
    save_iam_state(users, custom_roles, system_namespace=system_ns, context=context)
    print(f"[RAIOS] Deleted custom IAM role '{r}'.")


def list_iam_roles_data() -> list[dict[str, Any]]:
    context, system_ns, _ = get_kube_namespaces()
    _, custom_roles = load_iam_state(system_namespace=system_ns, context=context)
    out = [
        {"name": r, "builtin": True, "actions": sorted(ROLE_PERMISSIONS[r])}
        for r in BUILTIN_ROLES
    ]
    for r in sorted(custom_roles):
        out.append({"name": r, "builtin": False, "actions": sorted(custom_roles[r])})
    return out


def iam_role_list() -> None:
    roles = list_iam_roles_data()
    print("\nRAIOS IAM ROLES (BUILT-IN & CUSTOM)")
    print("----------------------------------------------------------------------------")
    print(f"{'Role':<20}{'Type':<12}{'Permitted Actions'}")
    print("----------------------------------------------------------------------------")
    for r in roles:
        kind = "built-in" if r["builtin"] else "custom"
        print(f"{r['name']:<20}{kind:<12}{', '.join(r['actions'])}")
    print("")


def validate_env(env: str) -> tuple[str, str]:
    key = (env or "").strip().lower().removeprefix("raios-")
    if key in ENV_TO_NAMESPACE:
        return key, ENV_TO_NAMESPACE[key]
    if key and len(key) <= 32 and _USER_RE.match(key) and key not in ("system", "default", "kube-system"):
        return key, f"raios-{key}"
    print(f"[RAIOS] Invalid environment '{env}'. Use dev, prod, workloads, or a custom VPC name (e.g. staging).")
    raise typer.Exit(code=1)


def user_sa_name(username: str) -> str:
    return f"raios-user-{username}"


def _role_rules(role: str) -> list[dict[str, Any]]:
    if role == "viewer":
        return [
            {
                "apiGroups": ["", "apps", "batch"],
                "resources": ["pods", "pods/log", "services", "deployments", "statefulsets", "jobs", "cronjobs"],
                "verbs": ["get", "list", "watch"],
            }
        ]
    if role == "deployer":
        return [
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
        ]
    # Namespace-scoped admin (still never cluster-admin)
    return [
        {
            "apiGroups": ["", "apps", "batch", "networking.k8s.io"],
            "resources": ["*"],
            "verbs": ["*"],
        }
    ]


def build_iam_user_rbac_manifests(
    username: str,
    *,
    role: str,
    namespace: str,
    actions: Optional[set[str]] = None,
) -> str:
    """
    Build least-privilege Kubernetes ServiceAccount + namespace-scoped Role +
    RoleBinding for a RAIOS IAM user.
    """
    sa_name = user_sa_name(username)
    role_name = f"raios-iam-{role}-role"
    binding_name = f"raios-iam-{username}-{role}-binding"
    labels = {
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "iam-user",
        "raios.io/iam-user": username,
        "raios.io/iam-role": role,
    }
    rules = _role_rules_for_actions(actions) if actions is not None else _role_rules(role)
    docs = [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": sa_name, "namespace": namespace, "labels": labels},
            "automountServiceAccountToken": False,
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": role_name, "namespace": namespace, "labels": labels},
            "rules": rules,
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": binding_name, "namespace": namespace, "labels": labels},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": role_name,
            },
            "subjects": [{"kind": "ServiceAccount", "name": sa_name, "namespace": namespace}],
        },
    ]
    return yaml.safe_dump_all(docs, sort_keys=False)


def iam_user_create(username: str, *, role: str = "viewer", env: str = "dev") -> dict[str, Any]:
    validate_username(username)
    env_key, target_ns = validate_env(env)
    context, system_ns, _ = get_kube_namespaces()
    users, custom_roles = load_iam_state(system_namespace=system_ns, context=context)
    role_key = validate_role(role, custom_roles=custom_roles)
    actions = set(custom_roles[role_key]) if role_key in custom_roles else ROLE_PERMISSIONS[role_key]

    ensure_namespace(namespace=target_ns, context=context)
    manifest = build_iam_user_rbac_manifests(username, role=role_key, namespace=target_ns, actions=actions)
    res = apply_manifest_yaml(manifest, namespace=target_ns, context=context)
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    entry = users.get(username) or {
        "username": username,
        "service_account": user_sa_name(username),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "roles": {},
    }
    entry["roles"][env_key] = role_key
    users[username] = entry
    save_iam_state(users, custom_roles, system_namespace=system_ns, context=context)

    print(f"\nRAIOS IAM USER READY ({username})")
    print("------------------------------------------------------------")
    print(f"ServiceAccount : {entry['service_account']} (namespace: {target_ns})")
    print(f"Assigned Role  : {role_key} in {env_key} ({target_ns})")
    print(f"Test Policy    : raios ztrust check {username} deploy prod\n")
    return entry


def iam_role_assign(username: str, *, role: str, env: str) -> dict[str, Any]:
    return iam_user_create(username, role=role, env=env)


def iam_user_delete(username: str) -> None:
    validate_username(username)
    context, system_ns, _ = get_kube_namespaces()
    users, custom_roles = load_iam_state(system_namespace=system_ns, context=context)
    if username not in users:
        print(f"[RAIOS] IAM user '{username}' not found.")
        raise typer.Exit(code=1)

    entry = users.pop(username)
    sa = user_sa_name(username)
    for env_key, role_key in (entry.get("roles") or {}).items():
        ns = ENV_TO_NAMESPACE.get(env_key)
        if not ns:
            continue
        run_kubectl("delete", "rolebinding", f"raios-iam-{username}-{role_key}-binding", "-n", ns, "--ignore-not-found=true", context=context)
        run_kubectl("delete", "serviceaccount", sa, "-n", ns, "--ignore-not-found=true", context=context)

    save_iam_state(users, custom_roles, system_namespace=system_ns, context=context)
    print(f"[RAIOS] Deleted IAM user '{username}' and revoked all Kubernetes RBAC bindings.")


def list_iam_users_data() -> list[dict[str, Any]]:
    context, system_ns, _ = get_kube_namespaces()
    users, _ = load_iam_state(system_namespace=system_ns, context=context)
    return [users[k] for k in sorted(users)]


def iam_user_list() -> None:
    items = list_iam_users_data()
    print("\nRAIOS IAM USERS & SCOPED ROLES")
    print("----------------------------------------------------------------------------")
    if not items:
        print("No custom IAM users yet. Create one with: raios iam user create alice --role deployer --env dev\n")
        return

    print(f"{'Username':<18}{'ServiceAccount':<24}{'Assigned Roles (env:role)'}")
    print("----------------------------------------------------------------------------")
    for u in items:
        roles = ", ".join(f"{e}:{r}" for e, r in sorted((u.get("roles") or {}).items())) or "none"
        print(f"{u['username']:<18}{u.get('service_account', '-'):<24}{roles}")
    print("")


def evaluate_custom_iam_user(username: str, action: str, env: str) -> Optional[dict[str, Any]]:
    """
    Look up a custom RAIOS IAM user in raios-iam-directory and evaluate whether
    their assigned role (built-in or custom) in `env` permits `action`.
    """
    context, system_ns, _ = get_kube_namespaces()
    users, custom_roles = load_iam_state(system_namespace=system_ns, context=context)
    user = users.get(username)
    if not user:
        return None

    assigned_role = (user.get("roles") or {}).get(env)
    if not assigned_role:
        return {
            "decision": "DENY",
            "principal": username,
            "action": action,
            "environment": env,
            "reason": f"IAM user '{username}' has no role assigned in '{env}' (Zero-Trust default-deny).",
        }

    allowed_actions = (
        set(custom_roles[assigned_role])
        if assigned_role in custom_roles
        else ROLE_PERMISSIONS.get(assigned_role, set())
    )
    if action in allowed_actions:
        return {
            "decision": "ALLOW",
            "principal": username,
            "action": action,
            "environment": env,
            "reason": f"IAM user '{username}' holds role '{assigned_role}' in '{env}', permitting '{action}'.",
        }
    return {
        "decision": "DENY",
        "principal": username,
        "action": action,
        "environment": env,
        "reason": f"IAM user '{username}' holds role '{assigned_role}' in '{env}'; action '{action}' is denied.",
    }
