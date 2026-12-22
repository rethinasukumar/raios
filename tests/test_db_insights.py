import json
from subprocess import CompletedProcess

from raioscli.control.db import db_insights_data


def test_db_insights_data_parses_pg_stat_json(monkeypatch):
    sample = {
        "version": "16.16",
        "max_connections": 100,
        "uptime_seconds": 3665,
        "db_size_pretty": "8412 kB",
        "db_size_bytes": 8613888,
        "stats": {
            "active_connections": 3,
            "xact_commit": 420,
            "xact_rollback": 2,
            "blks_read": 10,
            "blks_hit": 990,
            "cache_hit_ratio": 99.0,
            "deadlocks": 0,
        },
        "connections": {
            "total": 3,
            "active": 1,
            "idle": 2,
            "idle_in_tx": 0,
            "waiting": 0,
        },
        "active_queries": [
            {
                "pid": 142,
                "user": "raios",
                "state": "active",
                "wait_event": "CPU / None",
                "duration_sec": 0.012,
                "query": "SELECT * FROM accounts LIMIT 20",
            }
        ],
        "top_tables": [
            {
                "table_name": "accounts",
                "total_size": "32 kB",
                "live_rows": 12,
                "dead_rows": 0,
                "seq_scan": 5,
                "idx_scan": 40,
            }
        ],
    }

    monkeypatch.setattr("raioscli.control.db.get_kube_target", lambda: ("docker-desktop", "raios-workloads"))
    monkeypatch.setattr(
        "raioscli.control.db.get_secret_data",
        lambda *a, **kw: {"POSTGRES_USER": "raios", "POSTGRES_DB": "bank"},
    )
    monkeypatch.setattr(
        "raioscli.control.db.exec_command",
        lambda *a, **kw: CompletedProcess(
            args=["kubectl"],
            returncode=0,
            stdout=json.dumps(sample, indent=2) + "\n",
            stderr="",
        ),
    )

    data = db_insights_data("bank")
    assert data["name"] == "bank"
    assert data["database"] == "bank"
    assert data["stats"]["cache_hit_ratio"] == 99.0
    assert data["connections"]["active"] == 1
    assert data["top_tables"][0]["table_name"] == "accounts"
    assert data["active_queries"][0]["pid"] == 142


def test_docdb_insights_data_queries_postgres_container(monkeypatch):
    from raioscli.control.docdb import docdb_insights_data

    captured = {}

    def fake_exec(target, cmd, **kwargs):
        captured["target"] = target
        captured["container"] = kwargs.get("container")
        return CompletedProcess(
            args=["kubectl"],
            returncode=0,
            stdout=json.dumps(
                {
                    "version": "17.4",
                    "max_connections": 100,
                    "uptime_seconds": 120,
                    "db_size_pretty": "12 MB",
                    "stats": {"cache_hit_ratio": 99.8, "xact_commit": 50, "xact_rollback": 0, "deadlocks": 0},
                    "connections": {"total": 2, "active": 1, "idle": 1, "waiting": 0},
                    "active_queries": [],
                    "top_tables": [],
                },
                indent=2,
            ),
            stderr="",
        )

    monkeypatch.setattr("raioscli.control.docdb.get_kube_target", lambda: ("docker-desktop", "raios-workloads"))
    monkeypatch.setattr(
        "raioscli.control.docdb.get_secret_data",
        lambda *a, **kw: {"POSTGRES_USER": "raios", "POSTGRES_DB": "postgres"},
    )
    monkeypatch.setattr("raioscli.control.docdb.exec_command", fake_exec)

    data = docdb_insights_data("ploan")
    assert captured["target"] == "statefulset/raios-docdb-ploan"
    assert captured["container"] == "postgres"
    assert data["engine"] == "ferretdb-documentdb"
    assert data["stats"]["cache_hit_ratio"] == 99.8
