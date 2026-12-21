import yaml

from raioscli.control.autoscale import build_hpa_manifest
from raioscli.control.fiber import fiber_scale
from raioscli.control.ingress import render_caddyfile


def test_build_hpa_manifest_app_and_compute_asg():
    app_hpa = yaml.safe_load(
        build_hpa_manifest(
            "synthetic-bank",
            namespace="raios-workloads",
            target_kind="Deployment",
            target_name="synthetic-bank",
            min_replicas=1,
            max_replicas=4,
            cpu_percent=60,
        )
    )
    assert app_hpa["apiVersion"] == "autoscaling/v2"
    assert app_hpa["kind"] == "HorizontalPodAutoscaler"
    assert app_hpa["spec"]["scaleTargetRef"]["kind"] == "Deployment"
    assert app_hpa["spec"]["maxReplicas"] == 4

    vm_hpa = yaml.safe_load(
        build_hpa_manifest(
            "devbox",
            namespace="raios-workloads",
            target_kind="StatefulSet",
            target_name="raios-vm-devbox",
            min_replicas=1,
            max_replicas=3,
            cpu_percent=70,
        )
    )
    assert vm_hpa["spec"]["scaleTargetRef"]["kind"] == "StatefulSet"
    assert vm_hpa["spec"]["scaleTargetRef"]["name"] == "raios-vm-devbox"


def test_caddyfile_global_load_balancing_failover_and_round_robin():
    cf_failover = render_caddyfile(
        {
            "synthetic-bank": {
                "upstream": "synthetic-bank.raios-workloads.svc.cluster.local:8000",
                "peer_upstreams": ["192.168.18.96:8090"],
                "policy": "failover",
                "health_path": "/health",
            }
        },
        listen_port=8090,
    )
    assert "reverse_proxy synthetic-bank.raios-workloads.svc.cluster.local:8000 192.168.18.96:8090 {" in cf_failover
    assert "lb_policy first" in cf_failover
    assert "health_uri /health" in cf_failover

    cf_rr = render_caddyfile(
        {
            "synthetic-bank": {
                "upstream": "synthetic-bank.raios-workloads.svc.cluster.local:8000",
                "peer_upstreams": ["192.168.18.96:8090"],
                "policy": "round_robin",
                "health_path": "/health",
            }
        },
        listen_port=8090,
    )
    assert "lb_policy round_robin" in cf_rr


def test_fiber_scale_across_local_and_peer(monkeypatch):
    local_scaled = []
    remote_calls = []

    monkeypatch.setattr("raioscli.control.app.app_scale", lambda name, replicas: local_scaled.append((name, replicas)))
    monkeypatch.setattr(
        "raioscli.control.fiber.load_region_config",
        lambda required=False: {"region": {"name": "ap-sg-1"}},
    )
    monkeypatch.setattr(
        "raioscli.control.fiber.load_fiber_config",
        lambda: {
            "token": "local-tok",
            "peers": {
                "us-west-1": {"url": "http://192.168.18.96:8080", "token": "mac-tok"},
            },
        },
    )

    def fake_http(url, *, method="GET", token=None, body=None, timeout=10.0):
        remote_calls.append((url, token, body))
        return 200, {"state": "Ready"}, 25.0

    monkeypatch.setattr("raioscli.control.fiber._http_json", fake_http)

    res = fiber_scale("synthetic-bank", replicas=2, regions=["ap-sg-1", "us-west-1"])
    assert local_scaled == [("synthetic-bank", 2)]
    assert len(remote_calls) == 1
    assert remote_calls[0][0] == "http://192.168.18.96:8080/fiber/remote-scale"
    assert remote_calls[0][2] == {"name": "synthetic-bank", "replicas": 2}
    assert "ap-sg-1" in res["regions"] and "us-west-1" in res["regions"]
