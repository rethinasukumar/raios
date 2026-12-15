import subprocess
from typer.testing import CliRunner

from raioscli.main import app
from raioscli.control import app as app_control
from raioscli.control import destroy as destroy_control
from raioscli.control import node as node_control


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def test_region_init_and_show(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    init_res = runner.invoke(app, ["region", "init"])
    assert init_res.exit_code == 0
    assert (tmp_path / "region.yaml").exists()

    show_res = runner.invoke(app, ["region", "show"])
    assert show_res.exit_code == 0
    assert "docker-desktop" in show_res.stdout
    assert "docker-vmm" in show_res.stdout
    assert "raios-system" in show_res.stdout
    assert "raios-workloads" in show_res.stdout


def test_region_destroy_preserves_data_by_default(monkeypatch):
    cleaned: list[str] = []
    deleted_ns: list[str] = []

    monkeypatch.setattr(destroy_control, "is_available", lambda context: True)
    monkeypatch.setattr(destroy_control, "namespace_exists", lambda namespace, context: True)
    monkeypatch.setattr(
        destroy_control,
        "cleanup_managed_resources",
        lambda namespace, context: (cleaned.append(namespace) or _ok("cleaned")),
    )
    monkeypatch.setattr(
        destroy_control,
        "delete_namespace",
        lambda namespace, context: (deleted_ns.append(namespace) or _ok("deleted")),
    )

    safe_res = runner.invoke(app, ["region", "destroy"])
    assert safe_res.exit_code == 0
    assert cleaned == ["raios-workloads", "raios-system"]
    assert deleted_ns == []

    wipe_res = runner.invoke(app, ["region", "destroy", "--delete-data"])
    assert wipe_res.exit_code == 0
    assert deleted_ns == ["raios-workloads", "raios-system"]


def test_app_full_lifecycle_hello(monkeypatch):
    captured: dict[str, tuple] = {}

    monkeypatch.setattr(
        app_control,
        "deploy_manifest",
        lambda filename, namespace, context: _ok("deployment.apps/hello-raios created"),
    )
    monkeypatch.setattr(
        app_control,
        "wait_for_rollout",
        lambda name, namespace, context, timeout="120s": (
            captured.__setitem__("rollout", (name, namespace, context))
            or _ok("deployment 'hello-raios' successfully rolled out")
        ),
    )
    monkeypatch.setattr(
        app_control,
        "get_service_endpoint",
        lambda name, namespace, context: f"{name}.{namespace}.svc.cluster.local:80",
    )
    monkeypatch.setattr(
        app_control,
        "workload_status",
        lambda name, namespace, context: (
            captured.__setitem__("status", (name, namespace, context))
            or _ok("hello-raios   1/1     1            1")
        ),
    )
    monkeypatch.setattr(
        app_control,
        "workload_logs",
        lambda name, namespace, context, tail=100: (
            captured.__setitem__("logs", (name, tail)) or _ok("nginx started")
        ),
    )
    monkeypatch.setattr(
        app_control,
        "scale_workload",
        lambda name, replicas, namespace, context: (
            captured.__setitem__("scale", (name, replicas))
            or _ok("deployment.apps/hello-raios scaled")
        ),
    )
    monkeypatch.setattr(
        app_control,
        "restart_workload",
        lambda name, namespace, context: (
            captured.__setitem__("restart", (name,))
            or _ok("deployment.apps/hello-raios restarted")
        ),
    )
    monkeypatch.setattr(
        app_control,
        "delete_manifest",
        lambda filename, namespace, context: _ok("deployment.apps/hello-raios deleted"),
    )

    deploy_res = runner.invoke(app, ["app", "deploy", "hello"])
    assert deploy_res.exit_code == 0
    assert captured["rollout"][0] == "hello-raios"
    assert "hello-raios.raios-workloads.svc.cluster.local:80" in deploy_res.stdout

    status_res = runner.invoke(app, ["app", "status", "hello"])
    assert status_res.exit_code == 0
    assert captured["status"][0] == "hello-raios"

    logs_res = runner.invoke(app, ["app", "logs", "hello", "--tail", "50"])
    assert logs_res.exit_code == 0
    assert captured["logs"] == ("hello-raios", 50)

    scale_res = runner.invoke(app, ["app", "scale", "hello", "3"])
    assert scale_res.exit_code == 0
    assert captured["scale"] == ("hello-raios", 3)

    restart_res = runner.invoke(app, ["app", "restart", "hello"])
    assert restart_res.exit_code == 0
    assert captured["restart"] == ("hello-raios",)

    delete_res = runner.invoke(app, ["app", "delete", "hello"])
    assert delete_res.exit_code == 0
    assert "Application deleted: hello" in delete_res.stdout

    # Deleting by Kubernetes deployment name (as called by the Console UI) also succeeds
    delete_by_dep = runner.invoke(app, ["app", "delete", "hello-raios"])
    assert delete_by_dep.exit_code == 0
    assert "Application deleted: hello" in delete_by_dep.stdout


def test_app_deploy_unknown_exits_nonzero():
    res = runner.invoke(app, ["app", "deploy", "unknown-app"])
    assert res.exit_code == 1
    assert "Unknown application" in res.stdout


def test_node_list(monkeypatch):
    monkeypatch.setattr(
        node_control,
        "list_nodes",
        lambda context: _ok("NAME             STATUS   ROLES           AGE\ndocker-desktop   Ready    control-plane   1d"),
    )
    res = runner.invoke(app, ["node", "list"])
    assert res.exit_code == 0
    assert "docker-desktop" in res.stdout
