import subprocess
import yaml
from typer.testing import CliRunner

from raioscli.control import app as app_control
from raioscli.control import compute as compute_control
from raioscli.controlplane import app as cp_app
from raioscli.main import app


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def test_custom_container_app_deploy_and_delete(monkeypatch):
    applied: list[str] = []
    kubectl_calls: list[tuple] = []

    monkeypatch.setattr(
        app_control,
        "apply_manifest_yaml",
        lambda manifest, namespace, context: (applied.append(manifest) or _ok("applied")),
    )
    monkeypatch.setattr(
        app_control,
        "wait_for_rollout",
        lambda name, namespace, context, timeout="120s": _ok("rolled out"),
    )
    monkeypatch.setattr(
        app_control,
        "get_service_endpoint",
        lambda name, namespace, context: f"{name}.{namespace}.svc.cluster.local:8080",
    )
    monkeypatch.setattr(
        app_control,
        "run_kubectl",
        lambda *args, **kwargs: (kubectl_calls.append(args) or _ok("deleted")),
    )

    res = runner.invoke(
        app,
        [
            "app",
            "deploy",
            "my-web",
            "--image",
            "nginx:alpine",
            "--port",
            "8080",
            "--replicas",
            "2",
            "--env",
            "MODE=dev",
        ],
    )
    assert res.exit_code == 0
    assert "Container app deployed: my-web" in res.stdout

    docs = list(yaml.safe_load_all(applied[0]))
    assert [d["kind"] for d in docs] == ["Deployment", "Service"]
    dep, svc = docs
    assert dep["spec"]["replicas"] == 2
    container = dep["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == "nginx:alpine"
    assert container["env"] == [{"name": "MODE", "value": "dev"}]
    assert svc["spec"]["ports"][0]["port"] == 8080

    del_res = runner.invoke(app, ["app", "delete", "my-web"])
    assert del_res.exit_code == 0
    assert any("delete" in c and "my-web" in c for c in kubectl_calls)


def test_vm_style_compute_instance_lifecycle(monkeypatch):
    applied: list[str] = []
    kubectl_calls: list[tuple] = []
    exec_calls: list[tuple] = []

    monkeypatch.setattr(
        compute_control,
        "apply_manifest_yaml",
        lambda manifest, namespace, context: (applied.append(manifest) or _ok("applied")),
    )
    monkeypatch.setattr(
        compute_control,
        "wait_for_statefulset_rollout",
        lambda name, namespace, context, timeout="180s": _ok("rolled out"),
    )
    monkeypatch.setattr(
        compute_control,
        "run_kubectl",
        lambda *args, **kwargs: (kubectl_calls.append(args) or _ok("ok")),
    )
    monkeypatch.setattr(
        compute_control,
        "exec_interactive",
        lambda target, command, namespace, context: (exec_calls.append((target, command)) or 0),
    )

    create_res = runner.invoke(
        app,
        ["compute", "create", "devbox", "--os", "ubuntu", "--size", "medium", "--disk", "5Gi"],
    )
    assert create_res.exit_code == 0
    docs = list(yaml.safe_load_all(applied[0]))
    assert [d["kind"] for d in docs] == ["Service", "StatefulSet"]
    sts = docs[1]
    assert sts["metadata"]["name"] == "raios-vm-devbox"
    assert sts["spec"]["template"]["spec"]["containers"][0]["image"] == "ubuntu:24.04"
    assert sts["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"] == "5Gi"

    assert runner.invoke(app, ["compute", "stop", "devbox"]).exit_code == 0
    assert any("--replicas=0" in c for c in kubectl_calls)

    assert runner.invoke(app, ["compute", "start", "devbox"]).exit_code == 0
    assert any("--replicas=1" in c for c in kubectl_calls)

    assert runner.invoke(app, ["compute", "ssh", "devbox"]).exit_code == 0
    assert exec_calls[0][0] == "statefulset/raios-vm-devbox"

    kubectl_calls.clear()
    assert runner.invoke(app, ["compute", "delete", "devbox"]).exit_code == 0
    assert not any("pvc" in c for c in kubectl_calls)

    assert runner.invoke(app, ["compute", "delete", "devbox", "--delete-data"]).exit_code == 0
    assert any("pvc" in c for c in kubectl_calls)

    paths = set(cp_app.app.openapi()["paths"].keys())
    assert "/instances" in paths
    assert "/instances/{name}/start" in paths
    assert "/instances/{name}/stop" in paths
