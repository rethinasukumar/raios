import xml.etree.ElementTree as ET

import pytest

from raioscli.gateway import aws_gateway as gw
from raioscli.runtime import DatabaseRecord, RuntimeProvider, get_runtime, register_runtime


class _FakeRuntime(RuntimeProvider):
    name = "fake-runtime"

    def __init__(self):
        self.dbs: dict[str, DatabaseRecord] = {}

    def create_database(self, name: str, *, size: str = "1Gi", wait: bool = True) -> DatabaseRecord:
        gb = int("".join(c for c in size if c.isdigit()) or "1")
        rec = DatabaseRecord(
            name=name,
            engine="postgres",
            status="available",
            host=f"raios-db-{name}.raios-workloads.svc.cluster.local",
            port=5432,
            username="raios",
            storage_gb=gb,
        )
        self.dbs[name] = rec
        return rec

    def list_databases(self) -> list[DatabaseRecord]:
        return list(self.dbs.values())

    def delete_database(self, name: str, *, delete_data: bool = False) -> None:
        self.dbs.pop(name, None)

    def create_queue(self, name: str, *, persist: bool = True, size: str = "512Mi", wait: bool = True) -> None:
        pass

    def delete_queue(self, name: str, *, delete_data: bool = False) -> None:
        pass

    def create_bucket(self, bucket: str, *, wait: bool = True) -> None:
        pass

    def delete_bucket(self, bucket: str, *, force: bool = False) -> None:
        pass

    def deploy_app(self, name: str, *, wait: bool = True) -> None:
        pass

    def delete_app(self, name: str) -> None:
        pass


def test_runtime_registry_pluggability():
    rt = get_runtime("docker-desktop")
    assert rt.name == "docker-desktop"

    fake = _FakeRuntime()
    register_runtime("fake-runtime", lambda: fake)
    assert get_runtime("fake-runtime") is fake

    with pytest.raises(ValueError):
        get_runtime("does-not-exist")


def test_aws_gateway_rds_create_describe_delete(monkeypatch):
    fake = _FakeRuntime()
    monkeypatch.setattr(gw, "get_runtime", lambda: fake)

    # 1. CreateDBInstance
    create_resp = gw.handle_rds_action(
        "CreateDBInstance",
        {
            "DBInstanceIdentifier": "bank-rds",
            "Engine": "postgres",
            "DBInstanceClass": "db.t3.micro",
            "AllocatedStorage": "5",
        },
    )
    assert create_resp.status_code == 200
    root = ET.fromstring(create_resp.body)
    ns = {"rds": gw.RDS_XMLNS}
    assert root.find(".//rds:DBInstanceIdentifier", ns).text == "bank-rds"
    assert root.find(".//rds:Address", ns).text == "raios-db-bank-rds.raios-workloads.svc.cluster.local"
    assert root.find(".//rds:Port", ns).text == "5432"
    assert root.find(".//rds:AllocatedStorage", ns).text == "5"

    # 2. DescribeDBInstances
    desc_resp = gw.handle_rds_action("DescribeDBInstances", {})
    assert desc_resp.status_code == 200
    desc_root = ET.fromstring(desc_resp.body)
    ids = [el.text for el in desc_root.findall(".//rds:DBInstanceIdentifier", ns)]
    assert ids == ["bank-rds"]

    # 3. Describe missing DB -> 404 DBInstanceNotFound
    missing_resp = gw.handle_rds_action("DescribeDBInstances", {"DBInstanceIdentifier": "nope"})
    assert missing_resp.status_code == 404
    assert b"DBInstanceNotFound" in missing_resp.body

    # 4. Unsupported engine -> 400
    bad_eng = gw.handle_rds_action(
        "CreateDBInstance",
        {"DBInstanceIdentifier": "my-sql", "Engine": "mysql"},
    )
    assert bad_eng.status_code == 400
    assert b"InvalidParameterValue" in bad_eng.body

    # 5. DeleteDBInstance
    del_resp = gw.handle_rds_action("DeleteDBInstance", {"DBInstanceIdentifier": "bank-rds"})
    assert del_resp.status_code == 200
    assert fake.list_databases() == []


def test_gateway_health_and_floci_proxy_unreachable(monkeypatch):
    fake = _FakeRuntime()
    monkeypatch.setattr(gw, "get_runtime", lambda: fake)
    monkeypatch.setenv("RAIOS_FLOCI_URL", "http://127.0.0.1:59999")

    health = gw.gateway_health()
    assert health["status"] == "ok"
    assert health["runtime"]["provider"] == "fake-runtime"
    assert "CreateDBInstance" in health["intercepted_services"]["rds"]

    # Unreachable upstream returns clean 502 with port-forward hint
    def raise_url_err(*args, **kwargs):
        raise gw.URLError("connection refused")

    monkeypatch.setattr(gw, "_open_upstream", raise_url_err)
    resp = gw.proxy_to_floci(
        method="GET",
        path="health",
        query="",
        headers={},
        body=b"",
    )
    assert resp.status_code == 502
    assert b"port-forward" in resp.body


def test_auto_floci_port_forward_lifecycle(monkeypatch):
    from raioscli.control import aws as aws_control

    # Case 1: Floci service not deployed -> returns None gracefully
    monkeypatch.setattr(
        aws_control,
        "run_kubectl",
        lambda *a, **kw: type("R", (), {"returncode": 1, "stdout": "", "stderr": "NotFound"})(),
    )
    assert aws_control.start_floci_port_forward(local_port=14567, wait_seconds=0.5) is None

    # Case 2: Floci service exists -> starts Popen, probes socket, and stops cleanly
    class _DummyProc:
        pid = 12345
        stderr = None

        def __init__(self):
            self.terminated = False

        def poll(self):
            return None if not self.terminated else 0

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

    class _DummySock:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    dummy = _DummyProc()
    launched_cmds: list[list[str]] = []

    monkeypatch.setattr(
        aws_control,
        "run_kubectl",
        lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "svc/raios-floci", "stderr": ""})(),
    )
    monkeypatch.setattr(
        aws_control.subprocess,
        "Popen",
        lambda cmd, **kw: (launched_cmds.append(cmd) or dummy),
    )
    monkeypatch.setattr(
        aws_control.socket,
        "create_connection",
        lambda addr, timeout=0.25: _DummySock(),
    )

    proc = aws_control.start_floci_port_forward(local_port=14567, wait_seconds=1.0)
    assert proc is dummy
    assert "port-forward" in launched_cmds[0]
    assert "14567:4566" in launched_cmds[0]

    aws_control.stop_floci_port_forward(proc)
    assert dummy.terminated is True
