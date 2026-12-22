import json
from subprocess import CompletedProcess
import pytest
import typer
import yaml

from raioscli.control.network import (
    build_sg_allow_manifest,
    list_vpc_and_security_groups,
    sg_rule_name,
)
from raioscli.control.ztrust import (
    build_landing_zone_manifests,
    validate_vpc_name,
)


def _ok(stdout: str = "") -> CompletedProcess[str]:
    return CompletedProcess(args=["kubectl"], returncode=0, stdout=stdout, stderr="")


def test_build_sg_allow_manifest():
    raw = build_sg_allow_manifest(
        source="synthetic-bank",
        target="raios-db-bank",
        port=5432,
        namespace="raios-prod",
    )
    doc = yaml.safe_load(raw)
    assert doc["kind"] == "NetworkPolicy"
    assert doc["metadata"]["name"] == sg_rule_name("synthetic-bank", "raios-db-bank", 5432)
    assert doc["spec"]["podSelector"]["matchLabels"]["app"] == "raios-db-bank"
    rule = doc["spec"]["ingress"][0]
    assert rule["from"][0]["podSelector"]["matchLabels"]["app"] == "synthetic-bank"
    assert rule["ports"][0] == {"protocol": "TCP", "port": 5432}


def test_list_vpc_and_security_groups(monkeypatch):
    monkeypatch.setattr("raioscli.control.network.namespace_exists", lambda **kw: kw["namespace"] == "raios-prod")

    def fake_kubectl(*args, **kwargs):
        if args[0] == "get" and args[1] == "networkpolicy":
            return _ok(
                json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {"name": "raios-default-deny-ingress", "namespace": "raios-prod"},
                                "spec": {"podSelector": {}, "policyTypes": ["Ingress"]},
                            },
                            {
                                "metadata": {
                                    "name": "raios-sg-api-to-db-5432",
                                    "namespace": "raios-prod",
                                    "labels": {"raios.io/sg-source": "api", "raios.io/sg-target": "db"},
                                },
                                "spec": {
                                    "podSelector": {"matchLabels": {"app": "db"}},
                                    "ingress": [{"from": [{"podSelector": {"matchLabels": {"app": "api"}}}], "ports": [{"protocol": "TCP", "port": 5432}]}],
                                },
                            },
                        ]
                    }
                )
            )
        if args[0] == "get" and args[1] == "pods":
            return _ok(json.dumps({"items": [{}, {}]}))
        return _ok()

    monkeypatch.setattr("raioscli.control.network.run_kubectl", fake_kubectl)

    data = list_vpc_and_security_groups()
    assert len(data["vpcs"]) == 1
    assert data["vpcs"][0]["name"] == "raios-prod"
    assert data["vpcs"][0]["isolation"] == "Default-Deny"
    assert data["vpcs"][0]["pods"] == 2
    assert len(data["security_groups"]) == 2
    assert data["security_groups"][0]["action"] == "DENY"
    assert data["security_groups"][1]["ports"] == "TCP 5432"


def test_custom_vpc_manifest_and_validation():
    assert validate_vpc_name("raios-staging") == "staging"
    with pytest.raises(typer.Exit):
        validate_vpc_name("system")

    raw = build_landing_zone_manifests(
        "staging",
        pss_enforce="restricted",
        cpu_limit="3",
        mem_limit="3Gi",
    )
    docs = list(yaml.safe_load_all(raw))
    ns_doc = docs[0]
    assert ns_doc["kind"] == "Namespace"
    assert ns_doc["metadata"]["name"] == "raios-staging"
    assert ns_doc["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    assert ns_doc["metadata"]["labels"]["raios.io/resource-type"] == "landing-zone"

    quota_doc = next(d for d in docs if d["kind"] == "ResourceQuota")
    assert quota_doc["spec"]["hard"]["limits.cpu"] == "3"
    assert quota_doc["spec"]["hard"]["limits.memory"] == "3Gi"


def test_list_discovers_custom_vpc_namespaces(monkeypatch):
    monkeypatch.setattr(
        "raioscli.control.network.namespace_exists",
        lambda **kw: kw["namespace"] in ("raios-workloads", "raios-staging"),
    )

    def fake_kubectl(*args, **kwargs):
        if args[0] == "get" and args[1] == "namespaces":
            return _ok(json.dumps({"items": [{"metadata": {"name": "raios-staging"}}]}))
        if args[0] == "get" and args[1] == "networkpolicy":
            if "raios-staging" in args:
                return _ok(
                    json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {"name": "raios-default-deny-ingress", "namespace": "raios-staging"},
                                    "spec": {"podSelector": {}, "policyTypes": ["Ingress"]},
                                }
                            ]
                        }
                    )
                )
            return _ok(json.dumps({"items": []}))
        if args[0] == "get" and args[1] == "pods":
            return _ok(json.dumps({"items": []}))
        return _ok()

    monkeypatch.setattr("raioscli.control.network.run_kubectl", fake_kubectl)

    data = list_vpc_and_security_groups()
    names = {v["name"]: v for v in data["vpcs"]}
    assert "raios-staging" in names
    assert names["raios-staging"]["type"] == "Custom VPC"
    assert names["raios-staging"]["isolation"] == "Default-Deny"
    assert names["raios-staging"]["deletable"] is True
    assert names["raios-workloads"]["deletable"] is False


def test_app_vpc_and_iam_custom_env_integration():
    from raioscli.control.app import _resolve_target_namespace
    from raioscli.control.iam import validate_env
    from raioscli.control.ztrust import evaluate_ztrust_policy

    assert _resolve_target_namespace("raios-workloads", None) == "raios-workloads"
    assert _resolve_target_namespace("raios-workloads", "staging") == "raios-staging"
    assert _resolve_target_namespace("raios-workloads", "raios-prod") == "raios-prod"

    assert validate_env("staging") == ("staging", "raios-staging")
    assert validate_env("raios-payments") == ("payments", "raios-payments")
    with pytest.raises(typer.Exit):
        validate_env("system")

    assert evaluate_ztrust_policy("viewer", "read", "staging")["decision"] == "ALLOW"
    assert evaluate_ztrust_policy("dev-deployer", "deploy", "staging")["decision"] == "DENY"
    assert evaluate_ztrust_policy("admin", "deploy", "staging")["decision"] == "ALLOW"
