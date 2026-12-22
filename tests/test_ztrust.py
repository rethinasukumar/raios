import json
from subprocess import CompletedProcess
import yaml

from raioscli.control.ztrust import (
    build_landing_zone_manifests,
    evaluate_ztrust_policy,
    landing_zone_status,
    run_ztrust_audit,
)


def _ok(stdout: str = "") -> CompletedProcess[str]:
    return CompletedProcess(args=["kubectl"], returncode=0, stdout=stdout, stderr="")


def test_build_landing_zone_manifests_prod_is_restricted():
    docs = list(yaml.safe_load_all(build_landing_zone_manifests("prod")))
    kinds = [d["kind"] for d in docs]
    assert "Namespace" in kinds
    assert kinds.count("NetworkPolicy") == 3
    assert "ResourceQuota" in kinds
    assert "LimitRange" in kinds
    assert kinds.count("ServiceAccount") == 3
    assert kinds.count("Role") == 2
    assert kinds.count("RoleBinding") == 2

    ns = docs[0]
    assert ns["metadata"]["name"] == "raios-prod"
    assert ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"

    workload_sa = [d for d in docs if d["kind"] == "ServiceAccount" and d["metadata"]["name"] == "raios-workload-sa"][0]
    assert workload_sa["automountServiceAccountToken"] is False


def test_evaluate_ztrust_policy_boundaries():
    assert evaluate_ztrust_policy("dev-deployer", "deploy", "dev")["decision"] == "ALLOW"
    assert evaluate_ztrust_policy("dev-deployer", "deploy", "prod")["decision"] == "DENY"
    assert evaluate_ztrust_policy("prod-deployer", "deploy", "prod")["decision"] == "ALLOW"
    assert evaluate_ztrust_policy("prod-deployer", "delete", "prod")["decision"] == "DENY"
    assert evaluate_ztrust_policy("viewer", "read", "prod")["decision"] == "ALLOW"
    assert evaluate_ztrust_policy("viewer", "deploy", "dev")["decision"] == "DENY"
    assert evaluate_ztrust_policy("workload", "read", "dev")["decision"] == "DENY"
    assert evaluate_ztrust_policy("admin", "delete", "prod")["decision"] == "ALLOW"
    assert evaluate_ztrust_policy("unknown-bot", "read", "dev")["decision"] == "DENY"


def test_run_ztrust_audit_scores_100_when_hardened(monkeypatch):
    monkeypatch.setattr("raioscli.control.ztrust.namespace_exists", lambda **kw: True)

    def fake_kubectl(*args, **kwargs):
        if args[0] == "get" and args[1] == "networkpolicy":
            return _ok(json.dumps({"items": [{}, {}, {}]}))
        if args[0] == "get" and args[1] == "resourcequota":
            return _ok(json.dumps({"items": [{}]}))
        if args[0] == "get" and args[1] == "role":
            return _ok(json.dumps({"items": [{}, {}]}))
        if args[0] == "get" and args[1] == "pods":
            return _ok(
                json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {"name": "app-1"},
                                "spec": {"containers": [{"image": "postgres:16-alpine", "securityContext": {}}]},
                            }
                        ]
                    }
                )
            )
        return _ok()

    monkeypatch.setattr("raioscli.control.ztrust.run_kubectl", fake_kubectl)

    report = run_ztrust_audit()
    assert report["score"] == 100
    assert report["grade"] == "A"
    assert all(c["status"] == "PASS" for c in report["checks"])


def test_landing_zone_status_discovers_custom_envs(monkeypatch):
    monkeypatch.setattr("raioscli.control.ztrust.namespace_exists", lambda **kw: True)

    def fake_kubectl(*args, **kwargs):
        if args[0] == "get" and args[1] == "namespaces":
            return _ok(
                json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {
                                    "name": "raios-staging",
                                    "labels": {
                                        "raios.io/environment": "staging",
                                        "pod-security.kubernetes.io/enforce": "restricted",
                                    },
                                }
                            }
                        ]
                    }
                )
            )
        if args[0] == "get" and args[1] == "networkpolicy":
            return _ok(json.dumps({"items": [{}, {}, {}]}))
        if args[0] == "get" and args[1] == "resourcequota":
            return _ok(json.dumps({"items": [{}]}))
        if args[0] == "get" and args[1] == "role":
            return _ok(json.dumps({"items": [{}, {}]}))
        return _ok()

    monkeypatch.setattr("raioscli.control.ztrust.run_kubectl", fake_kubectl)

    data = landing_zone_status()
    by_ns = {e["namespace"]: e for e in data["environments"]}
    assert "raios-dev" in by_ns
    assert "raios-prod" in by_ns
    assert "raios-staging" in by_ns
    assert by_ns["raios-staging"]["custom"] is True
    assert by_ns["raios-staging"]["pss_enforce"] == "restricted"
    assert by_ns["raios-staging"]["network_policies"] == 3
