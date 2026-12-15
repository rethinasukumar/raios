import pytest
from fastapi import HTTPException

from raioscli.controlplane import app as cp
from raioscli.controlplane import state as cp_state
from raioscli.controlplane.models import Workload


@pytest.fixture(autouse=True)
def clean_controlplane_state():
    cp.reset_state()
    yield
    cp.reset_state()


def test_health_and_region():
    health = cp.health()
    assert health.status == "ok"

    ready = cp.readiness()
    assert ready.status == "ready"

    region = cp.get_region()
    assert region.name == "ap-sg-1"
    assert region.provider == "docker-desktop"


def test_least_loaded_scheduling_and_duplicate_conflict():
    first = cp.create_workload(Workload(name="web-1", image="nginx:alpine"))
    second = cp.create_workload(Workload(name="web-2", image="nginx:alpine"))
    third = cp.create_workload(Workload(name="web-3", image="nginx:alpine"))

    assert {first.selected_node, second.selected_node, third.selected_node} == {
        "dp-1",
        "dp-2",
        "dp-3",
    }

    with pytest.raises(HTTPException) as exc:
        cp.create_workload(Workload(name="web-1", image="nginx:alpine"))
    assert exc.value.status_code == 409


def test_node_maintenance_guard_and_transition():
    # Empty dataplane can enter maintenance (validates NodeStatus includes 'maintenance')
    updated = cp.update_node_status("dp-3", cp.NodeStatusUpdate(status="maintenance"))
    assert updated.status == "maintenance"

    # Place workload on dp-1, then attempt maintenance -> 409 Conflict
    cp.create_workload(Workload(name="api-1", image="nginx:alpine", node="dp-1"))
    with pytest.raises(HTTPException) as exc:
        cp.update_node_status("dp-1", cp.NodeStatusUpdate(status="maintenance"))
    assert exc.value.status_code == 409


def test_workload_lifecycle_and_reschedule():
    created = cp.create_workload(Workload(name="worker-1", image="busybox", node="dp-1"))
    assert created.workload.status == "scheduled"

    running = cp.update_workload_status("worker-1", cp.WorkloadStatusUpdate(status="running"))
    assert running.status == "running"

    with pytest.raises(HTTPException) as exc:
        cp.update_workload_status("worker-1", cp.WorkloadStatusUpdate(status="pending"))
    assert exc.value.status_code == 409

    moved = cp.reschedule_workload("worker-1")
    assert moved.previous_node == "dp-1"
    assert moved.selected_node != "dp-1"

    history = cp.scheduler_history(workload="worker-1", node=None, limit=100)
    assert len(history) == 2
    assert history[0].action == "rescheduled"

    summary = cp.cluster_summary()
    assert summary.workload_count == 1
    assert summary.running_nodes == 4


def test_sqlite_state_init_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(cp_state, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cp_state, "DB_PATH", tmp_path / "test_raios.db")

    cp_state.init_db()
    cp_state.init_db()

    conn = cp_state.get_connection()
    try:
        rows = conn.execute("SELECT name, status FROM nodes ORDER BY name").fetchall()
        assert [(r["name"], r["status"]) for r in rows] == [
            ("cp-1", "running"),
            ("dp-1", "running"),
            ("dp-2", "running"),
            ("dp-3", "running"),
        ]
    finally:
        conn.close()
