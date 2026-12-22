import json
from subprocess import CompletedProcess
import yaml

from raioscli.control.app import build_custom_app_manifests
from raioscli.control.registry import (
    REGISTRY_IMAGE,
    build_registry_manifests,
    registry_status_data,
)


def _ok(stdout: str = "") -> CompletedProcess[str]:
    return CompletedProcess(args=["kubectl"], returncode=0, stdout=stdout, stderr="")


def test_build_registry_manifests_persistent_loadbalancer():
    docs = list(yaml.safe_load_all(build_registry_manifests(system_namespace="raios-system", port=5000, storage_size="5Gi")))
    assert [d["kind"] for d in docs] == ["Service", "StatefulSet"]
    svc, sts = docs
    assert svc["spec"]["type"] == "LoadBalancer"
    assert svc["spec"]["ports"][0]["port"] == 5000
    assert sts["spec"]["template"]["spec"]["containers"][0]["image"] == REGISTRY_IMAGE
    assert sts["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"] == "5Gi"


def test_custom_app_uses_if_not_present_pull_policy():
    docs = list(yaml.safe_load_all(build_custom_app_manifests("my-api", image="localhost:5000/my-api:v1", namespace="raios-workloads")))
    dep = docs[0]
    assert dep["spec"]["template"]["spec"]["containers"][0]["imagePullPolicy"] == "IfNotPresent"


def test_registry_status_data_lists_catalog_and_tags(monkeypatch):
    monkeypatch.setattr(
        "raioscli.control.registry.run_kubectl",
        lambda *a, **kw: _ok(json.dumps({"spec": {"replicas": 1}, "status": {"readyReplicas": 1}})),
    )

    def fake_get(path, *, port=5000):
        if path == "/v2/_catalog":
            return {"repositories": ["my-api"]}
        if path == "/v2/my-api/tags/list":
            return {"name": "my-api", "tags": ["v1", "v2"]}
        return {}

    monkeypatch.setattr("raioscli.control.registry._registry_get_json", fake_get)

    st = registry_status_data()
    assert st["ready"] is True
    assert st["repositories"] == [{"name": "my-api", "tags": ["v1", "v2"]}]
