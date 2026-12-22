from subprocess import CompletedProcess
import yaml

from raioscli.control.metrics import (
    _metrics_history,
    build_metrics_server_manifests,
    collect_cluster_metrics,
    parse_cpu_millicores,
    parse_memory_mib,
    parse_percent,
)


def _ok(stdout: str = "") -> CompletedProcess[str]:
    return CompletedProcess(args=["kubectl"], returncode=0, stdout=stdout, stderr="")


def test_parse_units():
    assert parse_cpu_millicores("125m") == 125
    assert parse_cpu_millicores("2") == 2000
    assert parse_cpu_millicores("<unknown>") == 0
    assert parse_memory_mib("256Mi") == 256
    assert parse_memory_mib("2Gi") == 2048
    assert parse_memory_mib("2048Ki") == 2
    assert parse_percent("42%") == 42


def test_build_metrics_server_manifests_has_insecure_tls_flag():
    docs = list(yaml.safe_load_all(build_metrics_server_manifests()))
    deployments = [d for d in docs if d["kind"] == "Deployment"]
    assert len(deployments) == 1
    args = deployments[0]["spec"]["template"]["spec"]["containers"][0]["args"]
    assert "--kubelet-insecure-tls" in args
    assert "--metric-resolution=15s" in args


def test_collect_cluster_metrics_parses_nodes_pods_and_history(monkeypatch):
    _metrics_history.clear()

    def fake_kubectl(*args, **kwargs):
        if args[:2] == ("top", "nodes"):
            return _ok("desktop-control-plane   350m   8%   2048Mi   25%\n")
        if args[:2] == ("top", "pods") and "raios-workloads" in args:
            return _ok("raios-db-bank-0   20m   48Mi\nsynthetic-bank-abc   15m   96Mi\n")
        if args[:2] == ("top", "pods") and "raios-system" in args:
            return _ok("raios-floci-xyz   30m   180Mi\n")
        return _ok()

    monkeypatch.setattr("raioscli.control.metrics.run_kubectl", fake_kubectl)

    data = collect_cluster_metrics(record=True)
    assert data["ready"] is True
    assert len(data["nodes"]) == 1
    assert data["nodes"][0]["cpu_pct"] == 8
    assert len(data["pods"]) == 3
    # Sorted descending by memory
    assert data["pods"][0]["name"] == "raios-floci-xyz"
    assert data["pods"][0]["cpu_pct"] == round((30 * 100.0) / 65, 1)
    assert data["pods"][0]["memory_pct"] == round((180 * 100.0) / 324, 1)
    assert data["totals"]["cpu_m"] == 65
    assert data["totals"]["memory_mi"] == 324
    assert len(data["history"]) == 1
