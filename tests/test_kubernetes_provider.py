import subprocess
import pytest

from raioscli.providers import kubernetes as k8s


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["mock"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def _fail(stderr: str = "error", code: int = 1) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["mock"],
        returncode=code,
        stdout="",
        stderr=stderr,
    )


def test_resolve_manifest_works_outside_repo_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manifest = k8s.resolve_manifest("hello.yaml")
    assert manifest.exists()
    assert manifest.name == "hello.yaml"


def test_resolve_manifest_missing_raises():
    with pytest.raises(FileNotFoundError):
        k8s.resolve_manifest("does-not-exist.yaml")


def test_deploy_manifest_creates_namespace_and_applies(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *, input_text=None):
        calls.append(cmd)
        if cmd[-2:] == ["namespace", "raios-workloads"] and "get" in cmd:
            return _fail("NotFound")
        return _ok("ok")

    monkeypatch.setattr(k8s, "_run_command", fake_run)

    result = k8s.deploy_manifest("hello.yaml", namespace="raios-workloads", context="docker-desktop")
    assert result.returncode == 0
    assert any("create" in c and "namespace" in c for c in calls)
    assert any("apply" in c and "--context" in c and "docker-desktop" in c for c in calls)


def test_docker_runtime_info_parses_fields(monkeypatch):
    monkeypatch.setattr(
        k8s,
        "run_docker",
        lambda *args: _ok("27.5.1|Docker Desktop|linux|docker-desktop\n"),
    )
    info = k8s.docker_runtime_info()
    assert info == {
        "server_version": "27.5.1",
        "operating_system": "Docker Desktop",
        "os_type": "linux",
        "name": "docker-desktop",
    }


def test_context_exists_matches_exact_name(monkeypatch):
    monkeypatch.setattr(
        k8s,
        "run_kubectl",
        lambda *args, **kwargs: _ok("minikube\ndocker-desktop\n"),
    )
    assert k8s.context_exists("docker-desktop") is True
    assert k8s.context_exists("kind-dev") is False


def test_missing_binary_returns_127(monkeypatch):
    def raise_not_found(*args, **kwargs):
        raise FileNotFoundError("no such binary")

    monkeypatch.setattr(subprocess, "run", raise_not_found)
    result = k8s._run_command(["nonexistent-cli", "version"])
    assert result.returncode == 127
    assert "Command not found" in result.stderr


def test_kubernetes_version_and_default_storage_class(monkeypatch):
    def fake_kubectl(*args, **kwargs):
        if args[0] == "version":
            return _ok('{"serverVersion": {"gitVersion": "v1.31.2"}}')
        if args[:2] == ("get", "storageclass"):
            return _ok(
                '{"items": [{"metadata": {"name": "hostpath", "annotations": '
                '{"storageclass.kubernetes.io/is-default-class": "true"}}}]}'
            )
        if args[:2] == ("get", "service"):
            return _ok(
                '{"spec": {"clusterIP": "10.96.10.1", "ports": [{"port": 80}]}}'
            )
        return _fail("unexpected")

    monkeypatch.setattr(k8s, "run_kubectl", fake_kubectl)

    assert k8s.kubernetes_version() == "v1.31.2"
    assert k8s.default_storage_class() == "hostpath"
    endpoint = k8s.get_service_endpoint("hello-raios", namespace="raios-workloads")
    assert endpoint == "hello-raios.raios-workloads.svc.cluster.local:80 (ClusterIP 10.96.10.1)"
