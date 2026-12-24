import json
import re
from typing import Any
import typer
import yaml

from raioscli.control.region import get_kube_namespaces
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    exec_command,
    run_kubectl,
    wait_for_rollout,
)


INGRESS_IMAGE = "caddy:2-alpine"
INGRESS_RESOURCE_NAME = "raios-ingress"
INGRESS_CONFIGMAP = "raios-ingress-routes"
INGRESS_DEFAULT_PORT = 8090
NIP_DOMAIN = "127.0.0.1.nip.io"
LOCAL_DOMAIN = "raios.local"

_ROUTE_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_route_name(name: str) -> str:
    if not name or len(name) > 48 or not _ROUTE_RE.match(name):
        print(
            "[RAIOS] Invalid route name. Use lowercase letters, numbers, "
            "and hyphens (max 48 chars), e.g. 'synthetic-bank'."
        )
        raise typer.Exit(code=1)
    return name


def render_caddyfile(routes: dict[str, dict[str, Any]], *, listen_port: int = INGRESS_DEFAULT_PORT) -> str:
    """
    Render a clean Caddyfile mapping both `<name>.127.0.0.1.nip.io` (zero-config)
    and `<name>.raios.local` to their Kubernetes cluster Service endpoints.
    """
    lines = [
        "{",
        "    auto_https off",
        "    admin 127.0.0.1:2019",
        "}",
        "",
        f":{listen_port} {{",
        '    respond "RAIOS Local Ingress is running. Expose a service with: raios ingress expose <name> --port <port>" 200',
        "}",
        "",
    ]

    for name in sorted(routes):
        r = routes[name]
        upstream = r["upstream"]
        peer_upstreams: list[str] = r.get("peer_upstreams") or []
        policy = (r.get("policy") or "failover").lower()
        health_path = r.get("health_path") or "/health"
        hosts = [
            f"http://{name}.{NIP_DOMAIN}:{listen_port}",
            f"http://{name}.{LOCAL_DOMAIN}:{listen_port}",
            f"http://{name}.localhost:{listen_port}",
        ]
        lines.append(f"{', '.join(hosts)} {{")
        if peer_upstreams:
            all_upstreams = " ".join([upstream, *peer_upstreams])
            lb_policy = "round_robin" if policy == "round_robin" else "first"
            lines.append(f"    reverse_proxy {all_upstreams} {{")
            lines.append(f"        lb_policy {lb_policy}")
            lines.append(f"        health_uri {health_path}")
            lines.append("        health_interval 5s")
            lines.append("        health_timeout 3s")
            lines.append("        fail_duration 10s")
            lines.append("    }")
        else:
            lines.append(f"    reverse_proxy {upstream}")
        lines.append("}")
        lines.append("")

    return "\n".join(lines)


def build_ingress_manifests(
    *,
    system_namespace: str,
    routes: dict[str, dict[str, Any]],
    port: int = INGRESS_DEFAULT_PORT,
    image: str = INGRESS_IMAGE,
) -> str:
    """
    Build ultra-thin Caddy Ingress manifests (ConfigMap, LoadBalancer Service,
    Deployment ~18 MiB RAM) in raios-system.
    """
    labels = {
        "app": INGRESS_RESOURCE_NAME,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "ingress",
        "raios.io/engine": "caddy",
    }

    caddyfile = render_caddyfile(routes, listen_port=port)
    docs: list[dict[str, Any]] = [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": INGRESS_CONFIGMAP,
                "namespace": system_namespace,
                "labels": labels,
            },
            "data": {
                "routes.json": json.dumps({"port": port, "routes": routes}, indent=2),
                "Caddyfile": caddyfile,
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": INGRESS_RESOURCE_NAME,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "type": "LoadBalancer",
                "selector": {"app": INGRESS_RESOURCE_NAME},
                "ports": [
                    {
                        "name": "http",
                        "port": port,
                        "targetPort": port,
                    }
                ],
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "name": INGRESS_RESOURCE_NAME,
                "namespace": system_namespace,
                "labels": labels,
            },
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": {"app": INGRESS_RESOURCE_NAME}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "name": "caddy",
                                "image": image,
                                "imagePullPolicy": "IfNotPresent",
                                "command": ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"],
                                "ports": [{"name": "http", "containerPort": port}],
                                "resources": {
                                    "requests": {"cpu": "20m", "memory": "24Mi"},
                                    "limits": {"cpu": "200m", "memory": "128Mi"},
                                },
                                "readinessProbe": {
                                    "tcpSocket": {"port": port},
                                    "initialDelaySeconds": 2,
                                    "periodSeconds": 5,
                                },
                                "livenessProbe": {
                                    "tcpSocket": {"port": port},
                                    "initialDelaySeconds": 10,
                                    "periodSeconds": 10,
                                },
                                "volumeMounts": [
                                    {
                                        "name": "config",
                                        "mountPath": "/etc/caddy",
                                        "readOnly": True,
                                    }
                                ],
                            }
                        ],
                        "volumes": [
                            {
                                "name": "config",
                                "configMap": {"name": INGRESS_CONFIGMAP},
                            }
                        ],
                    },
                },
            },
        },
    ]
    return yaml.safe_dump_all(docs, sort_keys=False)


def load_ingress_state(*, system_namespace: str, context: str) -> tuple[int, dict[str, dict[str, Any]]]:
    res = run_kubectl(
        "get",
        "configmap",
        INGRESS_CONFIGMAP,
        "-n",
        system_namespace,
        "-o",
        "json",
        context=context,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return INGRESS_DEFAULT_PORT, {}
    try:
        cm = json.loads(res.stdout)
        raw = (cm.get("data") or {}).get("routes.json", "{}")
        payload = json.loads(raw)
        port = int(payload.get("port", INGRESS_DEFAULT_PORT))
        routes = payload.get("routes") or {}
        return port, routes
    except Exception:
        return INGRESS_DEFAULT_PORT, {}


def _reload_caddy(*, system_namespace: str, context: str, caddyfile: str) -> None:
    # Write directly to /tmp/Caddyfile inside the pod and hot-reload Caddy immediately
    # (bypasses kubelet's 30-60s ConfigMap volume sync delay while ConfigMap persists across restarts).
    reload_res = exec_command(
        f"deployment/{INGRESS_RESOURCE_NAME}",
        ["sh", "-c", "cat > /tmp/Caddyfile && caddy reload --config /tmp/Caddyfile --adapter caddyfile"],
        namespace=system_namespace,
        context=context,
        input_text=caddyfile,
    )
    if reload_res.returncode != 0:
        run_kubectl(
            "rollout",
            "restart",
            f"deployment/{INGRESS_RESOURCE_NAME}",
            "-n",
            system_namespace,
            context=context,
        )


def ingress_enable(
    *,
    port: int = INGRESS_DEFAULT_PORT,
    wait: bool = True,
    timeout: str = "120s",
) -> None:
    context, system_ns, _ = get_kube_namespaces()
    existing_port, routes = load_ingress_state(system_namespace=system_ns, context=context)
    effective_port = port or existing_port

    manifest = build_ingress_manifests(
        system_namespace=system_ns,
        routes=routes,
        port=effective_port,
    )
    res = apply_manifest_yaml(manifest, namespace=system_ns, context=context)
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for Local Ingress (deployment/{INGRESS_RESOURCE_NAME})...")
        roll = wait_for_rollout(INGRESS_RESOURCE_NAME, namespace=system_ns, context=context, timeout=timeout)
        if roll.stdout:
            print(roll.stdout.strip())
        if roll.returncode != 0:
            if roll.stderr:
                print(roll.stderr.strip())
            raise typer.Exit(code=1)

    print("\nRAIOS LOCAL INGRESS & DNS ENABLED (Caddy)")
    print("------------------------------------------------------------")
    print(f"Engine          : {INGRESS_IMAGE} (~24 MiB RAM)")
    print(f"Ingress Port    : {effective_port} (LoadBalancer -> localhost:{effective_port})")
    print(f"Zero-Config DNS : http://<app>.{NIP_DOMAIN}:{effective_port}")
    print(f"Localhost DNS   : http://<app>.localhost:{effective_port}")
    print(f"Custom Domain   : http://<app>.{LOCAL_DOMAIN}:{effective_port}")
    print("Next step       : raios ingress expose synthetic-bank --port 8000\n")


def ingress_expose(
    name: str,
    *,
    service: str | None = None,
    port: int = 8000,
    namespace: str | None = None,
    peers: list[str] | None = None,
    policy: str = "failover",
    health_path: str = "/health",
) -> dict[str, Any]:
    """
    Expose a Kubernetes Service through RAIOS Local Ingress so it is reachable
    without manual `kubectl port-forward`. Optionally pass Fiber peer regions
    for Global Multi-Region Load Balancing (`failover` or `round_robin`).
    """
    validate_route_name(name)
    context, system_ns, workloads_ns = get_kube_namespaces()
    target_ns = namespace or workloads_ns
    target_svc = service or name
    upstream = f"{target_svc}.{target_ns}.svc.cluster.local:{port}"

    ingress_port, routes = load_ingress_state(system_namespace=system_ns, context=context)

    peer_upstreams: list[str] = []
    if peers:
        from urllib.parse import urlparse
        from raioscli.control.fiber import load_fiber_config

        fiber_peers = (load_fiber_config().get("peers") or {})
        for peer_name in peers:
            p = fiber_peers.get(peer_name.strip().lower())
            if not p:
                print(f"[RAIOS] Warning: Fiber peer '{peer_name}' not found; skipping.")
                continue
            parsed = urlparse(p["url"])
            host = parsed.hostname
            if host:
                peer_upstreams.append(f"{host}:{ingress_port}")

    route_entry = {
        "name": name,
        "service": target_svc,
        "namespace": target_ns,
        "port": port,
        "upstream": upstream,
        "peer_upstreams": peer_upstreams,
        "policy": policy.lower(),
        "health_path": health_path,
        "url": f"http://{name}.localhost:{ingress_port}",
        "nip_url": f"http://{name}.{NIP_DOMAIN}:{ingress_port}",
        "local_url": f"http://{name}.{LOCAL_DOMAIN}:{ingress_port}",
    }
    routes[name] = route_entry

    manifest = build_ingress_manifests(
        system_namespace=system_ns,
        routes=routes,
        port=ingress_port,
    )
    res = apply_manifest_yaml(manifest, namespace=system_ns, context=context)
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    _reload_caddy(
        system_namespace=system_ns,
        context=context,
        caddyfile=render_caddyfile(routes, listen_port=ingress_port),
    )

    print(f"\nRAIOS INGRESS ROUTE EXPOSED ({name})")
    print("------------------------------------------------------------")
    print(f"Target Service  : {upstream}")
    if peer_upstreams:
        print(f"Global Peers    : {', '.join(peer_upstreams)} (policy={policy.lower()}, health={health_path})")
    print(f"Direct URL      : {route_entry['url']}")
    print(f"Zero-Config DNS : {route_entry['nip_url']}")
    print(f"Local DNS       : {route_entry['local_url']} (optional hosts entry)\n")
    return route_entry


def ingress_delete(name: str) -> None:
    validate_route_name(name)
    context, system_ns, _ = get_kube_namespaces()
    ingress_port, routes = load_ingress_state(system_namespace=system_ns, context=context)
    if name not in routes:
        print(f"[RAIOS] Ingress route '{name}' not found.")
        raise typer.Exit(code=1)

    del routes[name]
    manifest = build_ingress_manifests(
        system_namespace=system_ns,
        routes=routes,
        port=ingress_port,
    )
    res = apply_manifest_yaml(manifest, namespace=system_ns, context=context)
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    _reload_caddy(
        system_namespace=system_ns,
        context=context,
        caddyfile=render_caddyfile(routes, listen_port=ingress_port),
    )
    print(f"[RAIOS] Removed ingress route '{name}'.")


def ensure_ingress_route(
    name: str,
    *,
    port: int = 8000,
    namespace: str | None = None,
) -> str | None:
    """
    Best-effort auto-expose a route when RAIOS Local Ingress is enabled.
    Preserves any existing route (including multi-region failover peers).
    Returns the direct `http://<name>.localhost:<port>/` URL if exposed, else None.
    """
    try:
        context, system_ns, _ = get_kube_namespaces()
        dep = run_kubectl(
            "get",
            "deployment",
            INGRESS_RESOURCE_NAME,
            "-n",
            system_ns,
            context=context,
            timeout=5,
        )
        if dep.returncode != 0:
            return None
        ingress_port, routes = load_ingress_state(system_namespace=system_ns, context=context)
        if name in routes:
            return routes[name].get("url") or f"http://{name}.localhost:{ingress_port}"
        entry = ingress_expose(name, port=port, namespace=namespace)
        return entry.get("url")
    except Exception:
        return None


def ingress_list_data() -> dict[str, Any]:
    context, system_ns, _ = get_kube_namespaces()
    dep = run_kubectl(
        "get",
        "deployment",
        INGRESS_RESOURCE_NAME,
        "-n",
        system_ns,
        "-o",
        "json",
        context=context,
    )
    ready = False
    state = "Disabled"
    if dep.returncode == 0 and dep.stdout.strip():
        try:
            obj = json.loads(dep.stdout)
            desired = (obj.get("spec") or {}).get("replicas", 1)
            avail = (obj.get("status") or {}).get("readyReplicas", 0)
            ready = avail >= desired and desired > 0
            state = "Ready" if ready else "Starting"
        except json.JSONDecodeError:
            state = "Unknown"

    port, routes = load_ingress_state(system_namespace=system_ns, context=context)
    return {
        "enabled": dep.returncode == 0,
        "ready": ready,
        "state": state,
        "engine": INGRESS_IMAGE,
        "port": port,
        "routes": [routes[k] for k in sorted(routes)],
    }


def ingress_list() -> None:
    data = ingress_list_data()
    print(f"\nRAIOS LOCAL INGRESS & DNS ({data['state']} • port {data['port']})")
    print("----------------------------------------------------------------------------------")
    routes = data["routes"]
    if not routes:
        print("No routes exposed. Expose one with: raios ingress expose synthetic-bank --port 8000\n")
        return

    print(f"{'Route':<20}{'Direct URL':<38}{'Target Service'}")
    print("----------------------------------------------------------------------------------")
    for r in routes:
        print(f"{r['name']:<20}{r['url']:<38}{r['upstream']}")
    print("")


def ingress_disable() -> None:
    context, system_ns, _ = get_kube_namespaces()
    for kind, target in (
        ("deployment", INGRESS_RESOURCE_NAME),
        ("service", INGRESS_RESOURCE_NAME),
        ("configmap", INGRESS_CONFIGMAP),
    ):
        run_kubectl(
            "delete",
            kind,
            target,
            "-n",
            system_ns,
            "--ignore-not-found=true",
            context=context,
        )
    print("[RAIOS] Disabled Local Ingress & DNS.")
