import json
import subprocess
import yaml
from typer.testing import CliRunner

from raioscli.control import ai as ai_control
from raioscli.control import multicloud as mc_control
from raioscli.control import visibility as vis_control
from raioscli.controlplane import app as cp_app
from raioscli.controlplane import platform_router as pr
from raioscli.main import app


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def test_dmr_default_and_ollama_optional_ai_cli(monkeypatch):
    # Optional Ollama manifests still build cleanly
    rendered = ai_control.build_ollama_manifests(namespace="raios-workloads", storage_size="10Gi")
    docs = list(yaml.safe_load_all(rendered))
    assert [d["kind"] for d in docs] == ["Service", "StatefulSet"]
    assert docs[0]["spec"]["ports"][0]["port"] == 11434

    # Default backend: Docker Model Runner (0 K8s pod RAM)
    monkeypatch.setattr(ai_control, "dmr_available", lambda *a, **kw: True)
    monkeypatch.setattr(ai_control, "dmr_list_model_names", lambda *a, **kw: ["ai/smollm2"])
    monkeypatch.setattr(
        ai_control,
        "run_docker",
        lambda *args: _ok("MODEL        SIZE\nai/smollm2   256 MB\n") if "list" in args else _ok("ok"),
    )
    monkeypatch.setattr(
        ai_control,
        "post_dmr_chat",
        lambda model, prompt, **kw: "RAIOS is a local developer cloud.",
    )

    assert runner.invoke(app, ["ai", "enable"]).exit_code == 0
    assert runner.invoke(app, ["ai", "status"]).exit_code == 0
    assert runner.invoke(app, ["ai", "pull", "ai/smollm2"]).exit_code == 0

    models_res = runner.invoke(app, ["ai", "models"])
    assert models_res.exit_code == 0
    assert "ai/smollm2" in models_res.stdout

    chat_res = runner.invoke(app, ["ai", "chat", "ai/smollm2", "hello"])
    assert chat_res.exit_code == 0
    assert "local developer cloud" in chat_res.stdout

    ep_res = runner.invoke(app, ["ai", "endpoint"])
    assert ep_res.exit_code == 0
    assert "12434/engines/v1" in ep_res.stdout

    assert runner.invoke(app, ["ai", "disable"]).exit_code == 0


def test_gcp_and_azure_manifests_and_cli(monkeypatch):
    gcp_docs = list(yaml.safe_load_all(mc_control.build_cloud_emulator_manifests("gcp", system_namespace="raios-system")))
    assert [d["kind"] for d in gcp_docs] == ["PersistentVolumeClaim", "Service", "Deployment"]
    assert gcp_docs[1]["spec"]["ports"][0]["port"] == 4588
    assert gcp_docs[2]["spec"]["strategy"] == {"type": "Recreate"}

    az_docs = list(yaml.safe_load_all(mc_control.build_cloud_emulator_manifests("azure", system_namespace="raios-system")))
    assert [d["kind"] for d in az_docs] == ["PersistentVolumeClaim", "Service", "Deployment"]
    assert az_docs[1]["spec"]["ports"][0]["port"] == 4577
    assert az_docs[2]["spec"]["strategy"] == {"type": "Recreate"}

    monkeypatch.setattr(mc_control, "ensure_namespace", lambda *a, **kw: _ok("ok"))
    monkeypatch.setattr(mc_control, "apply_manifest_yaml", lambda *a, **kw: _ok("applied"))
    monkeypatch.setattr(mc_control, "wait_for_rollout", lambda *a, **kw: _ok("rolled out"))
    monkeypatch.setattr(mc_control, "run_kubectl", lambda *a, **kw: _ok("ok"))

    assert runner.invoke(app, ["gcp", "enable"]).exit_code == 0
    assert runner.invoke(app, ["gcp", "endpoint"]).exit_code == 0
    assert runner.invoke(app, ["gcp", "services"]).exit_code == 0
    assert runner.invoke(app, ["gcp", "disable"]).exit_code == 0

    assert runner.invoke(app, ["azure", "enable"]).exit_code == 0
    assert runner.invoke(app, ["azure", "endpoint"]).exit_code == 0
    assert runner.invoke(app, ["azure", "services"]).exit_code == 0
    assert runner.invoke(app, ["azure", "disable", "--delete-data"]).exit_code == 0


def test_unified_logs_and_new_openapi_routes(monkeypatch):
    def fake_kubectl(*args, **kwargs):
        if args[:2] == ("get", "pods") and args[3] == "raios-workloads":
            return _ok(
                json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {
                                    "name": "synthetic-bank-xyz",
                                    "namespace": "raios-workloads",
                                    "labels": {"app": "synthetic-bank"},
                                },
                                "spec": {"containers": [{"name": "bank-api"}]},
                            }
                        ]
                    }
                )
            )
        if args[0] == "logs":
            return _ok("INFO: Uvicorn running on http://0.0.0.0:8000\n")
        return _ok('{"items": []}')

    monkeypatch.setattr(vis_control, "run_kubectl", fake_kubectl)

    cli_res = runner.invoke(app, ["logs", "synthetic-bank", "--tail", "50"])
    assert cli_res.exit_code == 0
    assert "Uvicorn running" in cli_res.stdout

    api_res = pr.get_workload_logs("synthetic-bank", tail=50)
    assert api_res["target"] == "raios-workloads/synthetic-bank-xyz"
    assert "Uvicorn running" in api_res["logs"]

    paths = set(cp_app.app.openapi()["paths"].keys())
    for route in ("/ai/status", "/multicloud/status", "/logs/{name}"):
        assert route in paths
