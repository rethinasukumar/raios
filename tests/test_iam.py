import yaml

from raioscli.control.compute import build_instance_manifests
from raioscli.control.iam import (
    build_iam_user_rbac_manifests,
    evaluate_custom_iam_user,
)
from raioscli.control.ztrust import evaluate_ztrust_policy


def test_compute_instance_bootstraps_non_root_raios_user():
    docs = list(yaml.safe_load_all(build_instance_manifests("devbox", namespace="raios-workloads")))
    sts = [d for d in docs if d["kind"] == "StatefulSet"][0]
    pod_spec = sts["spec"]["template"]["spec"]
    assert pod_spec["automountServiceAccountToken"] is False
    cmd = " ".join(pod_spec["containers"][0]["command"])
    assert "raios-user" in cmd
    assert sts["metadata"]["labels"]["raios.io/default-user"] == "raios-user"


def test_build_iam_user_rbac_manifests_is_least_privilege():
    docs = list(yaml.safe_load_all(build_iam_user_rbac_manifests("alice", role="deployer", namespace="raios-dev")))
    assert [d["kind"] for d in docs] == ["ServiceAccount", "Role", "RoleBinding"]
    sa, role, binding = docs
    assert sa["metadata"]["name"] == "raios-user-alice"
    assert sa["automountServiceAccountToken"] is False
    assert role["metadata"]["name"] == "raios-iam-deployer-role"
    assert binding["subjects"][0]["name"] == "raios-user-alice"


def test_custom_iam_user_evaluated_by_ztrust_policy(monkeypatch):
    monkeypatch.setattr(
        "raioscli.control.iam.load_iam_state",
        lambda **kw: (
            {
                "alice": {
                    "username": "alice",
                    "service_account": "raios-user-alice",
                    "roles": {"dev": "deployer", "prod": "auditor"},
                }
            },
            {
                "auditor": ["read", "snapshot"],
            },
        ),
    )

    assert evaluate_custom_iam_user("alice", "deploy", "dev")["decision"] == "ALLOW"
    assert evaluate_custom_iam_user("alice", "read", "prod")["decision"] == "ALLOW"
    assert evaluate_custom_iam_user("alice", "snapshot", "prod")["decision"] == "ALLOW"
    assert evaluate_custom_iam_user("alice", "deploy", "prod")["decision"] == "DENY"
    assert evaluate_custom_iam_user("alice", "delete", "dev")["decision"] == "DENY"

    # End-to-end through ztrust policy evaluator
    assert evaluate_ztrust_policy("alice", "deploy", "dev")["decision"] == "ALLOW"
    assert evaluate_ztrust_policy("alice", "snapshot", "prod")["decision"] == "ALLOW"
    assert evaluate_ztrust_policy("alice", "deploy", "prod")["decision"] == "DENY"
