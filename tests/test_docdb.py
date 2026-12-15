import pytest
import typer
import yaml

from raioscli.control.docdb import (
    DOCUMENTDB_POSTGRES_IMAGE,
    FERRETDB_IMAGE,
    FERRETDB_PORT,
    build_ferretdb_manifests,
    validate_docdb_name,
)
from raioscli.controlplane.platform_router import list_docdbs


def test_validate_docdb_name():
    assert validate_docdb_name("catalog") == "catalog"
    assert validate_docdb_name("user-profiles-1") == "user-profiles-1"
    with pytest.raises(typer.Exit):
        validate_docdb_name("Invalid_Name")


def test_build_ferretdb_manifests():
    raw = build_ferretdb_manifests(
        "catalog",
        namespace="raios-workloads",
        password="secret-pass",
        storage_size="2Gi",
    )
    docs = list(yaml.safe_load_all(raw))
    assert len(docs) == 3
    secret, svc, sts = docs

    assert secret["kind"] == "Secret"
    assert secret["metadata"]["name"] == "raios-docdb-catalog-credentials"
    assert secret["stringData"]["MONGODB_URI"].startswith("mongodb://raios:secret-pass@raios-docdb-catalog.")
    assert "127.0.0.1:5432" in secret["stringData"]["FERRETDB_POSTGRESQL_URL"]

    assert svc["kind"] == "Service"
    assert svc["spec"]["ports"][0]["port"] == FERRETDB_PORT

    assert sts["kind"] == "StatefulSet"
    containers = sts["spec"]["template"]["spec"]["containers"]
    assert len(containers) == 2
    assert containers[0]["image"] == DOCUMENTDB_POSTGRES_IMAGE
    assert containers[1]["image"] == FERRETDB_IMAGE
    vct = sts["spec"]["volumeClaimTemplates"][0]
    assert vct["spec"]["resources"]["requests"]["storage"] == "2Gi"


def test_build_ferretdb_manifests_without_secret():
    raw = build_ferretdb_manifests(
        "catalog",
        namespace="raios-workloads",
        password="secret-pass",
        include_secret=False,
    )
    docs = list(yaml.safe_load_all(raw))
    assert len(docs) == 2
    assert [d["kind"] for d in docs] == ["Service", "StatefulSet"]


def test_controlplane_docdbs_list(monkeypatch):
    monkeypatch.setattr(
        "raioscli.controlplane.platform_router._kubectl_items",
        lambda kind, **kwargs: [
            {
                "metadata": {
                    "name": "raios-docdb-catalog",
                    "labels": {"raios.io/docdb": "catalog"},
                },
                "spec": {"replicas": 1},
                "status": {"readyReplicas": 1},
            }
        ]
        if kind == "statefulsets"
        else [],
    )
    data = list_docdbs()
    assert len(data) == 1
    assert data[0]["name"] == "catalog"
    assert data[0]["engine"] == "ferretdb"
    assert data[0]["protocol"] == "mongodb"
    assert data[0]["state"] == "Ready"
