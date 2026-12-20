import json
from subprocess import CompletedProcess
import yaml

from raioscli.control.network import (
    build_sg_allow_manifest,
    list_vpc_and_security_groups,
    sg_rule_name,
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
