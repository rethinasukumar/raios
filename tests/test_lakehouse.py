import json
import pytest
import yaml

from raioscli.control import db as db_mod
from raioscli.control import lakehouse as lh_mod


def test_lakehouse_pure_sql_query():
    res = lh_mod.lakehouse_query_data("SELECT 42 AS answer, 'raios' AS platform;")
    assert res["columns"] == ["answer", "platform"]
    assert res["rows"] == [[42, "raios"]]
    assert res["row_count"] == 1
    assert res["fetched_s3_files"] == 0
    assert res["elapsed_ms"] >= 0


def test_lakehouse_empty_sql_raises():
    with pytest.raises(ValueError, match="cannot be empty"):
        lh_mod.lakehouse_query_data("   ")


def test_lakehouse_s3_glob_json_query(monkeypatch):
    sample_reports = {
        ("statements", "plant-dna/report-1.json"): json.dumps({
            "plant_a": "Helianthus annuus (Sunflower)",
            "plant_b": "Oryza sativa (Rice)",
            "similarity_pct": 91.67,
            "mismatches": 5,
        }).encode("utf-8"),
        ("statements", "plant-dna/report-2.json"): json.dumps({
            "plant_a": "Zea mays (Corn)",
            "plant_b": "Oryza sativa (Rice)",
            "similarity_pct": 95.0,
            "mismatches": 3,
        }).encode("utf-8"),
    }

    monkeypatch.setattr(
        lh_mod,
        "get_kube_target",
        lambda: ("docker-desktop", "raios-workloads"),
    )
    monkeypatch.setattr(
        lh_mod,
        "_list_s3_objects",
        lambda bucket, *, namespace, context: [
            {"bucket": "statements", "key": "plant-dna/report-1.json", "uri": "s3://statements/plant-dna/report-1.json", "size": "120B", "format": "json"},
            {"bucket": "statements", "key": "plant-dna/report-2.json", "uri": "s3://statements/plant-dna/report-2.json", "size": "120B", "format": "json"},
        ],
    )
    monkeypatch.setattr(
        lh_mod,
        "_fetch_s3_object_bytes",
        lambda bucket, key, *, namespace, context: sample_reports.get((bucket, key)),
    )

    res = lh_mod.lakehouse_query_data(
        "SELECT plant_a, similarity_pct FROM read_json_auto('s3://statements/plant-dna/*.json') ORDER BY similarity_pct DESC;"
    )
    assert res["fetched_s3_files"] == 2
    assert res["row_count"] == 2
    assert res["rows"][0][0] == "Zea mays (Corn)"
    assert res["rows"][0][1] == 95.0


def test_mysql_manifests_and_engine_normalization():
    assert db_mod.normalize_db_engine("postgres") == "postgresql"
    assert db_mod.normalize_db_engine("PostgreSQL") == "postgresql"
    assert db_mod.normalize_db_engine("mysql") == "mysql"
    assert db_mod.normalize_db_engine("mariadb") == "mysql"

    manifest = db_mod.build_mysql_manifests(
        "shop",
        namespace="raios-workloads",
        password="secret-pw",
        storage_size="2Gi",
    )
    docs = list(yaml.safe_load_all(manifest))
    assert len(docs) == 3
    secret_doc, svc_doc, sts_doc = docs
    assert secret_doc["kind"] == "Secret"
    assert secret_doc["stringData"]["ENGINE"] == "mysql"
    assert secret_doc["stringData"]["MYSQL_PORT"] == "3306"
    assert "mysql://raios:secret-pw@raios-db-shop.raios-workloads.svc.cluster.local:3306/shop" in secret_doc["stringData"]["DATABASE_URL"]
    assert svc_doc["spec"]["ports"][0]["port"] == 3306
    assert sts_doc["metadata"]["labels"]["raios.io/engine"] == "mysql"
    assert sts_doc["spec"]["template"]["spec"]["containers"][0]["image"] == db_mod.MYSQL_IMAGE
