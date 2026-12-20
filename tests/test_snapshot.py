import json
from subprocess import CompletedProcess

import pytest
import typer

from raioscli.control.snapshot import (
    snapshot_create,
    snapshot_delete,
    snapshot_export,
    snapshot_import,
    snapshot_list,
    snapshot_restore,
    validate_snapshot_name,
)


def _ok_str(stdout: str = "") -> CompletedProcess[str]:
    return CompletedProcess(args=["kubectl"], returncode=0, stdout=stdout, stderr="")


def _ok_bytes(stdout: bytes = b"") -> CompletedProcess[bytes]:
    return CompletedProcess(args=["kubectl"], returncode=0, stdout=stdout, stderr=b"")


def test_validate_snapshot_name():
    assert validate_snapshot_name("pre-migration") == "pre-migration"
    assert validate_snapshot_name("snap_2026") == "snap_2026"
    with pytest.raises(typer.Exit):
        validate_snapshot_name("../escape")


def test_snapshot_create_export_import_restore_and_delete(monkeypatch, tmp_path):
    snap_root = tmp_path / "snapshots"
    monkeypatch.setenv("RAIOS_SNAPSHOT_DIR", str(snap_root))
    monkeypatch.setattr("raioscli.control.snapshot.is_available", lambda **kw: True)
    monkeypatch.setattr("raioscli.control.snapshot.namespace_exists", lambda **kw: True)
    monkeypatch.setattr("raioscli.control.snapshot.exec_command", lambda *a, **kw: _ok_str())
    monkeypatch.setattr("raioscli.control.snapshot.restart_statefulset", lambda *a, **kw: _ok_str())

    def fake_kubectl(*args, **kwargs):
        if args[0] == "get" and args[1] == "statefulsets":
            selector = args[5]
            if "database" in selector:
                return _ok_str(
                    json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {"name": "raios-db-bank", "labels": {"raios.io/database": "bank"}},
                                    "status": {"readyReplicas": 1},
                                }
                            ]
                        }
                    )
                )
            if "docdb" in selector:
                return _ok_str(
                    json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {"name": "raios-docdb-catalog", "labels": {"raios.io/docdb": "catalog"}},
                                    "status": {"readyReplicas": 1},
                                }
                            ]
                        }
                    )
                )
            if "queue" in selector:
                return _ok_str(
                    json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {"name": "raios-queue-transactions", "labels": {"raios.io/queue": "transactions"}},
                                    "status": {"readyReplicas": 1},
                                }
                            ]
                        }
                    )
                )
        return _ok_str()

    restored_targets: list[str] = []

    def fake_exec_binary(target, command, *, namespace, context, container=None, input_bytes=None):
        if input_bytes is not None:
            restored_targets.append(target)
            return _ok_bytes()
        if "pg_dump" in " ".join(command):
            return _ok_bytes(b"-- SQL dump\nSELECT 1;\n")
        if "dump.rdb" in " ".join(command):
            return _ok_bytes(b"REDIS0011")
        if "tar -czf" in " ".join(command):
            return _ok_bytes(b"FAKE_FLOCI_TAR_GZ")
        return _ok_bytes()

    monkeypatch.setattr("raioscli.control.snapshot.run_kubectl", fake_kubectl)
    monkeypatch.setattr("raioscli.control.snapshot._exec_binary", fake_exec_binary)

    # 1. Create
    snap_dir = snapshot_create("pre-migration")
    manifest = json.loads((snap_dir / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["databases"]) == 1
    assert len(manifest["docdbs"]) == 1
    assert len(manifest["queues"]) == 1
    assert manifest["floci"] is True
    assert "databases/bank.sql" in manifest["checksums"]

    # 2. List
    snapshot_list()

    # 3. Export -> Delete -> Import -> Restore
    archive = snapshot_export("pre-migration", out_path=str(tmp_path / "backup.tar.gz"))
    assert archive.exists()

    snapshot_delete("pre-migration")
    assert not snap_dir.exists()

    imported = snapshot_import(str(archive), name="restored-copy")
    assert (imported / "manifest.json").exists()

    snapshot_restore("restored-copy")
    assert "statefulset/raios-db-bank" in restored_targets
    assert "statefulset/raios-docdb-catalog" in restored_targets
    assert "statefulset/raios-queue-transactions" in restored_targets
    assert "deployment/raios-floci" in restored_targets


def test_snapshot_restore_detects_checksum_tampering(monkeypatch, tmp_path):
    snap_root = tmp_path / "snapshots"
    monkeypatch.setenv("RAIOS_SNAPSHOT_DIR", str(snap_root))
    snap_dir = snap_root / "tampered"
    (snap_dir / "databases").mkdir(parents=True)
    sql_file = snap_dir / "databases" / "bank.sql"
    sql_file.write_bytes(b"corrupted data")
    (snap_dir / "manifest.json").write_text(
        json.dumps(
            {
                "name": "tampered",
                "databases": [{"name": "bank", "resource": "raios-db-bank", "file": "databases/bank.sql"}],
                "checksums": {"databases/bank.sql": "0" * 64},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(typer.Exit):
        snapshot_restore("tampered")
