import json
import subprocess
from typer.testing import CliRunner

from raioscli.control import visibility as vis
from raioscli.main import app


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def _ok_json(payload: dict) -> subprocess.CompletedProcess[str]:
    return _ok(json.dumps(payload))


def test_compute_list_aggregates_workloads(monkeypatch):
    def fake_kubectl(*args, **kwargs):
        kind = args[1]
        ns = args[3]
        if ns == "raios-workloads" and kind == "deployments":
            return _ok_json(
                {
                    "items": [
                        {
                            "metadata": {
                                "name": "synthetic-bank",
                                "labels": {"raios.io/resource-type": "application"},
                            },
                            "spec": {"replicas": 1},
                            "status": {"readyReplicas": 1},
                        }
                    ]
                }
            )
        if ns == "raios-workloads" and kind == "statefulsets":
            return _ok_json(
                {
                    "items": [
                        {
                            "metadata": {
                                "name": "raios-db-bank",
                                "labels": {"raios.io/resource-type": "database"},
                            },
                            "spec": {"replicas": 1},
                            "status": {"readyReplicas": 1},
                        }
                    ]
                }
            )
        return _ok_json({"items": []})

    monkeypatch.setattr(vis, "run_kubectl", fake_kubectl)

    res = runner.invoke(app, ["compute", "list"])
    assert res.exit_code == 0
    assert "synthetic-bank" in res.stdout
    assert "raios-db-bank" in res.stdout
    assert "Ready" in res.stdout


def test_workload_show_reports_placement_restarts_and_failure_reasons(monkeypatch):
    def fake_kubectl(*args, **kwargs):
        if args[:2] == ("get", "pods") and args[3] == "raios-workloads":
            return _ok_json(
                {
                    "items": [
                        {
                            "metadata": {
                                "name": "synthetic-bank-abc12",
                                "namespace": "raios-workloads",
                                "labels": {"app": "synthetic-bank"},
                            },
                            "spec": {
                                "nodeName": "docker-desktop",
                                "containers": [
                                    {
                                        "name": "bank-api",
                                        "resources": {"requests": {"cpu": "100m", "memory": "192Mi"}},
                                    }
                                ],
                            },
                            "status": {
                                "phase": "Pending",
                                "podIP": "10.1.0.15",
                                "containerStatuses": [
                                    {
                                        "name": "bank-api",
                                        "ready": False,
                                        "restartCount": 2,
                                        "state": {"waiting": {"reason": "ImagePullBackOff"}},
                                    }
                                ],
                            },
                        }
                    ]
                }
            )
        if args[:2] == ("top", "pods"):
            return _ok("synthetic-bank-abc12   25m   120Mi\n")
        return _ok_json({"items": []})

    monkeypatch.setattr(vis, "run_kubectl", fake_kubectl)

    res = runner.invoke(app, ["workload", "show", "synthetic-bank"])
    assert res.exit_code == 0
    assert "docker-desktop" in res.stdout
    assert "ImagePullBackOff" in res.stdout
    assert "100m/192Mi" in res.stdout
    assert "25m" in res.stdout


def test_workload_events_and_node_workloads(monkeypatch):
    def fake_kubectl(*args, **kwargs):
        if args[:2] == ("get", "events") and args[3] == "raios-workloads":
            return _ok_json(
                {
                    "items": [
                        {
                            "type": "Warning",
                            "reason": "FailedScheduling",
                            "involvedObject": {"name": "synthetic-bank-abc12"},
                            "message": "0/1 nodes available: insufficient memory",
                        }
                    ]
                }
            )
        if args[:2] == ("get", "pods") and "--field-selector" in args and args[3] == "raios-workloads":
            return _ok_json(
                {
                    "items": [
                        {
                            "metadata": {"name": "raios-db-bank-0", "namespace": "raios-workloads"},
                            "spec": {"nodeName": "docker-desktop", "containers": [{"name": "postgres"}]},
                            "status": {
                                "phase": "Running",
                                "podIP": "10.1.0.22",
                                "containerStatuses": [{"name": "postgres", "ready": True, "restartCount": 0}],
                            },
                        }
                    ]
                }
            )
        return _ok_json({"items": []})

    monkeypatch.setattr(vis, "run_kubectl", fake_kubectl)

    ev_res = runner.invoke(app, ["workload", "events", "synthetic-bank"])
    assert ev_res.exit_code == 0
    assert "FailedScheduling" in ev_res.stdout
    assert "insufficient memory" in ev_res.stdout

    nw_res = runner.invoke(app, ["node", "workloads", "docker-desktop"])
    assert nw_res.exit_code == 0
    assert "raios-db-bank-0" in nw_res.stdout
    assert "10.1.0.22" in nw_res.stdout
