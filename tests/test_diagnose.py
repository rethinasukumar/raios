import json
import subprocess
from typer.testing import CliRunner

from raioscli.control import deploy as deploy_control
from raioscli.control import diagnose as diag_control
from raioscli.main import app


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def test_diagnose_degraded_workload_with_ai(monkeypatch):
    def fake_kubectl(*args, **kwargs):
        if args[:2] == ("get", "pods") and args[3] == "raios-workloads":
            return _ok(
                json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {
                                    "name": "synthetic-bank-123",
                                    "namespace": "raios-workloads",
                                    "labels": {"app": "synthetic-bank"},
                                },
                                "spec": {"nodeName": "desktop-control-plane", "containers": [{"name": "bank-api"}]},
                                "status": {
                                    "phase": "Pending",
                                    "containerStatuses": [
                                        {
                                            "name": "bank-api",
                                            "ready": False,
                                            "restartCount": 1,
                                            "state": {"waiting": {"reason": "ImagePullBackOff"}},
                                        }
                                    ],
                                },
                            }
                        ]
                    }
                )
            )
        if args[:2] == ("get", "events") and args[3] == "raios-workloads":
            return _ok(
                json.dumps(
                    {
                        "items": [
                            {
                                "type": "Warning",
                                "reason": "Failed",
                                "involvedObject": {"name": "synthetic-bank-123"},
                                "message": "ErrImagePull: pull access denied",
                            }
                        ]
                    }
                )
            )
        return _ok('{"items": []}')

    monkeypatch.setattr(diag_control, "run_kubectl", fake_kubectl)
    monkeypatch.setattr(diag_control, "fetch_workload_logs", lambda name, tail=25: (True, "pod", "pull error"))
    monkeypatch.setattr(
        diag_control,
        "_summarize_with_local_ai",
        lambda **kw: "Image pull failed for bank-api; verify image tag and run raios workload events synthetic-bank.",
    )

    res = runner.invoke(app, ["diagnose", "synthetic-bank"])
    assert res.exit_code == 0
    assert "Health : Degraded" in res.stdout
    assert "ImagePullBackOff" in res.stdout
    assert "AI Operational Summary" in res.stdout
    assert "Image pull failed" in res.stdout


def test_diagnose_missing_exits_nonzero(monkeypatch):
    monkeypatch.setattr(diag_control, "run_kubectl", lambda *a, **kw: _ok('{"items": []}'))
    monkeypatch.setattr(diag_control, "fetch_workload_logs", lambda name, tail=25: (False, name, "not found"))

    res = runner.invoke(app, ["diagnose", "does-not-exist", "--no-ai"])
    assert res.exit_code == 1
    assert "Health : Missing" in res.stdout


def test_region_deploy_auto_enables_tiny_ai(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["region", "init"])

    events: list[str] = []
    monkeypatch.setattr(deploy_control, "docker_available", lambda: True)
    monkeypatch.setattr(deploy_control, "context_exists", lambda ctx: True)
    monkeypatch.setattr(deploy_control, "is_available", lambda context: True)
    monkeypatch.setattr(deploy_control, "ensure_namespace", lambda namespace, context: _ok(f"namespace/{namespace} ok"))
    monkeypatch.setattr(deploy_control, "kubernetes_version", lambda context: "v1.36.1")
    monkeypatch.setattr(deploy_control, "default_storage_class", lambda context: "standard")
    monkeypatch.setattr(deploy_control, "aws_enable", lambda wait=True: events.append("aws_enable"))
    monkeypatch.setattr(deploy_control, "cloud_enable", lambda cloud, wait=True: events.append(f"cloud:{cloud}"))
    monkeypatch.setattr(deploy_control, "ai_enable", lambda wait=True: events.append("ai_enable"))
    monkeypatch.setattr(deploy_control, "ai_list_model_names", lambda: [])
    monkeypatch.setattr(deploy_control, "ai_pull", lambda m: events.append(f"ai_pull:{m}"))
    monkeypatch.setattr(
        deploy_control,
        "start_console_background",
        lambda host="127.0.0.1", port=8080: (events.append(f"console:{port}") or True),
    )

    res = runner.invoke(app, ["region", "deploy"])
    assert res.exit_code == 0
    assert events == ["aws_enable", "ai_enable", "ai_pull:ai/smollm2", "console:8080"]
    assert "Enabled (Floci :4566)" in res.stdout
    assert "Enabled (Docker Model Runner, ai/smollm2)" in res.stdout
    assert "http://127.0.0.1:8080/console" in res.stdout

    # With --with-multicloud --no-ai --no-console, GCP & Azure are enabled and AI/console skipped
    events.clear()
    res_mc = runner.invoke(app, ["region", "deploy", "--with-multicloud", "--no-ai", "--no-console"])
    assert res_mc.exit_code == 0
    assert events == ["aws_enable", "cloud:gcp", "cloud:azure"]

    # With --no-aws --no-ai --no-console, all optional components are skipped
    events.clear()
    res_min = runner.invoke(app, ["region", "deploy", "--no-aws", "--no-ai", "--no-console"])
    assert res_min.exit_code == 0
    assert events == []
    assert "Disabled (--no-aws)" in res_min.stdout
    assert "Disabled (--no-ai)" in res_min.stdout
    assert "Disabled (--no-console)" in res_min.stdout
