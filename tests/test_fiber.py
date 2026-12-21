from pathlib import Path
import pytest
from fastapi import HTTPException

from raioscli.control.fiber import (
    fiber_failover,
    fiber_init,
    fiber_peer_add,
    fiber_peer_remove,
    fiber_status_data,
    load_fiber_config,
)
from raioscli.controlplane.platform_router import _verify_fiber_bearer


def test_fiber_init_peer_add_status_and_remove(monkeypatch, tmp_path):
    cfg_file = tmp_path / "fiber.json"
    monkeypatch.setenv("RAIOS_FIBER_FILE", str(cfg_file))
    monkeypatch.setattr("raioscli.control.fiber.is_available", lambda **kw: True)
    monkeypatch.setattr("raioscli.control.fiber.normalized_arch", lambda: "amd64")
    monkeypatch.setattr("raioscli.control.fiber.detect_mesh_ip", lambda: "100.64.0.10")

    def fake_http(url, *, method="GET", token=None, body=None, timeout=10.0):
        if url.endswith("/fiber/identity"):
            return 200, {"region": "us-west-1", "arch": "arm64", "os": "Darwin", "workloads": 3}, 12.4
        return 404, {}, 1.0

    monkeypatch.setattr("raioscli.control.fiber._http_json", fake_http)

    info = fiber_init(port=8080)
    assert info["mesh_ip"] == "100.64.0.10"
    assert len(info["token"]) >= 20

    peer = fiber_peer_add("us-west-1", "http://100.64.0.11:8080", token="mac-secret")
    assert peer["arch"] == "arm64"
    assert peer["os"] == "Darwin"

    st = fiber_status_data()
    assert len(st["peers"]) == 1
    assert st["peers"][0]["state"] == "Online"
    assert st["peers"][0]["cross_arch"] is True
    assert st["peers"][0]["latency_ms"] == 12.4

    fiber_peer_remove("us-west-1")
    assert load_fiber_config()["peers"] == {}


def test_fiber_bearer_token_enforcement(monkeypatch, tmp_path):
    cfg_file = tmp_path / "fiber.json"
    monkeypatch.setenv("RAIOS_FIBER_FILE", str(cfg_file))
    monkeypatch.delenv("RAIOS_FIBER_TOKEN", raising=False)

    # Not initialized -> 403
    with pytest.raises(HTTPException) as exc:
        _verify_fiber_bearer("Bearer anything")
    assert exc.value.status_code == 403

    monkeypatch.setenv("RAIOS_FIBER_TOKEN", "top-secret-fiber-key")

    # Missing header -> 401
    with pytest.raises(HTTPException) as exc2:
        _verify_fiber_bearer(None)
    assert exc2.value.status_code == 401

    # Wrong token -> 403
    with pytest.raises(HTTPException) as exc3:
        _verify_fiber_bearer("Bearer wrong-key")
    assert exc3.value.status_code == 403

    # Correct token -> passes
    _verify_fiber_bearer("Bearer top-secret-fiber-key")


def test_fiber_failover_streams_snapshot_to_peer(monkeypatch, tmp_path):
    cfg_file = tmp_path / "fiber.json"
    monkeypatch.setenv("RAIOS_FIBER_FILE", str(cfg_file))
    monkeypatch.setattr(
        "raioscli.control.fiber.load_fiber_config",
        lambda: {
            "token": "local-tok",
            "peers": {
                "us-west-1": {"region": "us-west-1", "url": "http://100.64.0.11:8080", "token": "mac-tok", "arch": "arm64"}
            },
        },
    )
    monkeypatch.setattr("raioscli.control.fiber.snapshot_create", lambda name, overwrite=True: tmp_path / name)

    def fake_export(name, *, out_path):
        Path(out_path).write_bytes(b"FAKE_TAR_GZ_PAYLOAD")
        return Path(out_path)

    monkeypatch.setattr("raioscli.control.fiber.snapshot_export", fake_export)

    captured = {}

    def fake_http(url, *, method="GET", token=None, body=None, timeout=10.0):
        captured["url"] = url
        captured["token"] = token
        captured["body"] = body
        return 201, {"state": "Ready"}, 250.0

    monkeypatch.setattr("raioscli.control.fiber._http_json", fake_http)

    res = fiber_failover("synthetic-bank", to_region="us-west-1", snapshot_name="failover-test")
    assert res["target_region"] == "us-west-1"
    assert captured["url"] == "http://100.64.0.11:8080/fiber/receive-backup"
    assert captured["token"] == "mac-tok"
    assert captured["body"]["deploy_app"] == "synthetic-bank"
    assert captured["body"]["restore"] is True
