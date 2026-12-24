import pytest
import typer
import yaml

from raioscli.control.ingress import (
    INGRESS_IMAGE,
    build_ingress_manifests,
    render_caddyfile,
    validate_route_name,
)


def test_validate_route_name():
    assert validate_route_name("synthetic-bank") == "synthetic-bank"
    assert validate_route_name("api-v2") == "api-v2"
    with pytest.raises(typer.Exit):
        validate_route_name("Invalid_Route!")


def test_render_caddyfile_maps_localhost_nip_and_raios_local():
    routes = {
        "synthetic-bank": {
            "upstream": "synthetic-bank.raios-workloads.svc.cluster.local:8000",
        }
    }
    cf = render_caddyfile(routes, listen_port=8090)
    assert "http://synthetic-bank.localhost:8090" in cf
    assert "http://synthetic-bank.127.0.0.1.nip.io:8090" in cf
    assert "http://synthetic-bank.raios.local:8090" in cf
    assert "reverse_proxy synthetic-bank.raios-workloads.svc.cluster.local:8000" in cf


def test_build_ingress_manifests_uses_caddy_loadbalancer():
    raw = build_ingress_manifests(
        system_namespace="raios-system",
        routes={"web": {"upstream": "web.raios-workloads.svc.cluster.local:80"}},
        port=8090,
    )
    docs = list(yaml.safe_load_all(raw))
    assert [d["kind"] for d in docs] == ["ConfigMap", "Service", "Deployment"]
    cm, svc, dep = docs
    assert "Caddyfile" in cm["data"]
    assert "routes.json" in cm["data"]
    assert svc["spec"]["type"] == "LoadBalancer"
    assert svc["spec"]["ports"][0]["port"] == 8090
    assert dep["spec"]["template"]["spec"]["containers"][0]["image"] == INGRESS_IMAGE


def test_ensure_ingress_route_preserves_existing_and_exposes_new(monkeypatch):
    from subprocess import CompletedProcess
    from raioscli.control import ingress

    monkeypatch.setattr(ingress, "get_kube_namespaces", lambda: ("docker-desktop", "raios-system", "raios-workloads"))
    monkeypatch.setattr(
        ingress,
        "run_kubectl",
        lambda *a, **kw: CompletedProcess(args=["kubectl"], returncode=0, stdout="ok", stderr=""),
    )

    # 1. Existing route (e.g. with failover peers) is preserved without re-exposing
    exposed: list[str] = []
    monkeypatch.setattr(
        ingress,
        "load_ingress_state",
        lambda **kw: (8090, {"synthetic-bank": {"url": "http://synthetic-bank.localhost:8090", "peer_upstreams": ["1.2.3.4:8090"]}}),
    )
    monkeypatch.setattr(ingress, "ingress_expose", lambda name, **kw: (exposed.append(name) or {"url": f"http://{name}.localhost:8090"}))
    assert ingress.ensure_ingress_route("synthetic-bank", port=8000) == "http://synthetic-bank.localhost:8090"
    assert exposed == []

    # 2. Missing route is auto-exposed
    assert ingress.ensure_ingress_route("plant-dna", port=8000) == "http://plant-dna.localhost:8090"
    assert exposed == ["plant-dna"]
