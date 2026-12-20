import json
from subprocess import CompletedProcess

from raioscli.control.lifecycle import (
    PRE_STOP_REPLICAS_ANN,
    PRE_STOP_SUSPENDED_ANN,
    region_restart,
    region_start,
    region_stop,
)


def _ok(stdout: str = "") -> CompletedProcess:
    return CompletedProcess(args=["kubectl"], returncode=0, stdout=stdout, stderr="")


def test_region_stop_scales_to_zero_and_preserves_pvcs(monkeypatch):
    calls: list[tuple[str, ...]] = []
    console_stopped = []

    monkeypatch.setattr("raioscli.control.lifecycle.is_available", lambda **kw: True)
    monkeypatch.setattr("raioscli.control.lifecycle.namespace_exists", lambda **kw: True)
    monkeypatch.setattr(
        "raioscli.control.lifecycle.stop_console_background",
        lambda: console_stopped.append(True) or True,
    )

    def fake_kubectl(*args, **kwargs):
        calls.append(args)
        if args[0] == "get" and args[1] == "deployment":
            ns = args[3]
            if ns == "raios-workloads":
                return _ok(
                    json.dumps(
                        {
                            "items": [
                                {"metadata": {"name": "synthetic-bank"}, "spec": {"replicas": 2}},
                            ]
                        }
                    )
                )
            return _ok(
                json.dumps(
                    {
                        "items": [
                            {"metadata": {"name": "raios-floci"}, "spec": {"replicas": 1}},
                        ]
                    }
                )
            )
        if args[0] == "get" and args[1] == "statefulset":
            ns = args[3]
            if ns == "raios-workloads":
                return _ok(
                    json.dumps(
                        {
                            "items": [
                                {"metadata": {"name": "raios-db-bank"}, "spec": {"replicas": 1}},
                                {"metadata": {"name": "raios-compute-devbox"}, "spec": {"replicas": 0}},
                            ]
                        }
                    )
                )
            return _ok(json.dumps({"items": []}))
        if args[0] == "get" and args[1] == "cronjob":
            ns = args[3]
            if ns == "raios-workloads":
                return _ok(
                    json.dumps(
                        {
                            "items": [
                                {"metadata": {"name": "raios-cron-reconciliation"}, "spec": {"suspend": False}},
                            ]
                        }
                    )
                )
            return _ok(json.dumps({"items": []}))
        if args[0] == "get" and args[1] == "pvc":
            return _ok(json.dumps({"items": [{"metadata": {"name": "data-raios-db-bank-0"}}]}))
        return _ok()

    monkeypatch.setattr("raioscli.control.lifecycle.run_kubectl", fake_kubectl)

    region_stop()

    assert console_stopped == [True]
    # Never deletes anything (PVCs preserved)
    assert not any(c[0] == "delete" for c in calls)
    # Annotated & scaled running workloads only (skipped already-0 devbox)
    assert any(
        c[0] == "annotate" and c[1] == "deployment/synthetic-bank" and f"{PRE_STOP_REPLICAS_ANN}=2" in c
        for c in calls
    )
    assert any(c[0] == "scale" and c[1] == "deployment/synthetic-bank" and "--replicas=0" in c for c in calls)
    assert any(c[0] == "scale" and c[1] == "statefulset/raios-db-bank" and "--replicas=0" in c for c in calls)
    assert not any(c[0] == "scale" and c[1] == "statefulset/raios-compute-devbox" for c in calls)
    assert any(c[0] == "patch" and c[1] == "cronjob" and c[2] == "raios-cron-reconciliation" for c in calls)


def test_region_start_restores_saved_replicas_in_dependency_order(monkeypatch):
    scaled: list[tuple[str, str, str]] = []
    console_started = []

    monkeypatch.setattr("raioscli.control.lifecycle.is_available", lambda **kw: True)
    monkeypatch.setattr("raioscli.control.lifecycle.namespace_exists", lambda **kw: True)
    monkeypatch.setattr(
        "raioscli.control.lifecycle.start_console_background",
        lambda **kw: console_started.append(True) or True,
    )

    def fake_kubectl(*args, **kwargs):
        if args[0] == "scale":
            scaled.append((args[4], args[1], args[2]))
            return _ok()
        if args[0] == "get" and args[1] == "deployment":
            ns = args[3]
            if ns == "raios-system":
                return _ok(
                    json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {
                                        "name": "raios-floci",
                                        "annotations": {PRE_STOP_REPLICAS_ANN: "1"},
                                    },
                                    "spec": {"replicas": 0},
                                }
                            ]
                        }
                    )
                )
            return _ok(
                json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {
                                    "name": "synthetic-bank",
                                    "annotations": {PRE_STOP_REPLICAS_ANN: "2"},
                                },
                                "spec": {"replicas": 0},
                            }
                        ]
                    }
                )
            )
        if args[0] == "get" and args[1] == "statefulset":
            ns = args[3]
            if ns == "raios-workloads":
                return _ok(
                    json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {
                                        "name": "raios-db-bank",
                                        "annotations": {PRE_STOP_REPLICAS_ANN: "1"},
                                    },
                                    "spec": {"replicas": 0},
                                },
                                {
                                    "metadata": {"name": "raios-compute-devbox"},
                                    "spec": {"replicas": 0},
                                },
                            ]
                        }
                    )
                )
            return _ok(json.dumps({"items": []}))
        if args[0] == "get" and args[1] == "cronjob":
            ns = args[3]
            if ns == "raios-workloads":
                return _ok(
                    json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {
                                        "name": "raios-cron-reconciliation",
                                        "annotations": {PRE_STOP_SUSPENDED_ANN: "false"},
                                    },
                                    "spec": {"suspend": True},
                                }
                            ]
                        }
                    )
                )
            return _ok(json.dumps({"items": []}))
        if args[0] == "get" and args[1] == "pvc":
            return _ok(json.dumps({"items": []}))
        return _ok()

    monkeypatch.setattr("raioscli.control.lifecycle.run_kubectl", fake_kubectl)

    region_start(wait=False)

    assert console_started == [True]
    # Dependency order: system Floci -> workloads StatefulSet DB -> workloads Deployment App
    assert scaled == [
        ("raios-system", "deployment/raios-floci", "--replicas=1"),
        ("raios-workloads", "statefulset/raios-db-bank", "--replicas=1"),
        ("raios-workloads", "deployment/synthetic-bank", "--replicas=2"),
    ]


def test_region_restart_rolls_workloads_in_order(monkeypatch):
    restarted: list[tuple[str, str]] = []

    monkeypatch.setattr("raioscli.control.lifecycle.is_available", lambda **kw: True)
    monkeypatch.setattr("raioscli.control.lifecycle.namespace_exists", lambda **kw: True)
    monkeypatch.setattr("raioscli.control.lifecycle.stop_console_background", lambda: True)
    monkeypatch.setattr("raioscli.control.lifecycle.start_console_background", lambda **kw: True)

    def fake_kubectl(*args, **kwargs):
        if args[0] == "rollout" and args[1] == "restart":
            restarted.append((args[4], args[2]))
            return _ok()
        if args[0] == "get" and args[1] == "deployment":
            ns = args[3]
            name = "raios-floci" if ns == "raios-system" else "synthetic-bank"
            return _ok(json.dumps({"items": [{"metadata": {"name": name}, "spec": {"replicas": 1}}]}))
        if args[0] == "get" and args[1] == "statefulset":
            ns = args[3]
            if ns == "raios-workloads":
                return _ok(json.dumps({"items": [{"metadata": {"name": "raios-db-bank"}, "spec": {"replicas": 1}}]}))
            return _ok(json.dumps({"items": []}))
        if args[0] == "get" and args[1] == "pvc":
            return _ok(json.dumps({"items": []}))
        return _ok()

    monkeypatch.setattr("raioscli.control.lifecycle.run_kubectl", fake_kubectl)

    region_restart(wait=False)

    assert restarted == [
        ("raios-system", "deployment/raios-floci"),
        ("raios-workloads", "statefulset/raios-db-bank"),
        ("raios-workloads", "deployment/synthetic-bank"),
    ]
