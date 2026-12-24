import pytest
from fastapi import HTTPException

from raioscli.controlplane import app as cp_app
from raioscli.controlplane import platform_router as pr


@pytest.fixture(autouse=True)
def clean_ops():
    pr.reset_operations()
    yield
    pr.reset_operations()


def test_console_ui_html_and_openapi_routes():
    resp = cp_app.console_ui()
    body = resp.body.decode("utf-8")
    assert "Your Personal Distributed Cloud" in body
    assert "confirm-modal" in body
    assert "Confirm destructive action" in body

    schema = cp_app.app.openapi()
    paths = set(schema["paths"].keys())
    for required in (
        "/health",
        "/ready",
        "/region",
        "/nodes",
        "/apps",
        "/jobs",
        "/functions",
        "/databases",
        "/queues",
        "/storage",
        "/operations",
        "/operations/{operation_id}",
        "/console",
    ):
        assert required in paths, f"Missing OpenAPI route: {required}"


def test_platform_ready_and_overview(monkeypatch):
    monkeypatch.setattr(pr.k8s, "is_available", lambda context: True)
    monkeypatch.setattr(pr.k8s, "docker_available", lambda: True)
    monkeypatch.setattr(pr.k8s, "kubernetes_version", lambda context: "v1.31.2")
    monkeypatch.setattr(pr.k8s, "default_storage_class", lambda context: "hostpath")
    monkeypatch.setattr(pr.k8s, "namespace_exists", lambda ns, context: True)
    monkeypatch.setattr(
        pr.k8s,
        "run_kubectl",
        lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": '{"items": []}', "stderr": ""})(),
    )

    ready = pr.platform_ready()
    assert ready["status"] == "Ready"
    assert ready["kubernetes_version"] == "v1.31.2"
    assert ready["default_storage_class"] == "hostpath"

    overview = pr.platform_overview()
    assert overview["kubernetes"]["ready"] is True
    assert overview["kubernetes"]["docker_ready"] is True


def test_tracked_operations_for_apps_db_queue_storage(monkeypatch):
    monkeypatch.setattr(pr, "app_deploy", lambda name, **kw: None)
    monkeypatch.setattr(pr, "db_create", lambda name, engine="postgres", size="1Gi", wait=False: None)
    monkeypatch.setattr(pr, "queue_create", lambda name, persist=True, size="512Mi", wait=False: None)
    monkeypatch.setattr(pr, "storage_create", lambda bucket, wait=False: None)

    app_op = pr.create_app(pr.AppCreateRequest(name="hello", wait=False))
    assert app_op.state == "Ready"
    assert app_op.resource_type == "application"

    fetched = pr.get_operation(app_op.id)
    assert fetched.id == app_op.id
    assert fetched.request_id == app_op.request_id

    db_op = pr.create_database(pr.DatabaseCreateRequest(name="bank"))
    q_op = pr.create_queue(pr.QueueCreateRequest(name="transactions"))
    b_op = pr.create_bucket(pr.StorageCreateRequest(bucket="statements"))
    assert all(op.state == "Ready" for op in (db_op, q_op, b_op))
    assert len(pr.list_operations()) == 4

    with pytest.raises(HTTPException) as exc:
        pr.create_app(pr.AppCreateRequest(name="nonexistent"))
    assert exc.value.status_code == 400
