import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import secrets
import socket
import tempfile
import time
from typing import Any, Optional
import urllib.error
import urllib.request
import typer

from raioscli.control.region import get_kube_namespaces, load_region_config
from raioscli.control.snapshot import snapshot_create, snapshot_export
from raioscli.providers.kubernetes import is_available, run_kubectl


def fiber_config_path() -> Path:
    override = os.environ.get("RAIOS_FIBER_FILE")
    if override:
        return Path(override)
    return Path.home() / ".raios" / "fiber.json"


def normalized_arch() -> str:
    m = (platform.machine() or "").lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if m in ("arm64", "aarch64"):
        return "arm64"
    return m or "unknown"


def detect_mesh_ip() -> str:
    """
    Prefer Tailscale / Headscale / WireGuard CGNAT IP (100.64.0.0/10) if active,
    otherwise fall back to the primary LAN IPv4 address.
    """
    candidates: list[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                candidates.append(ip)
    except OSError:
        pass

    for ip in candidates:
        parts = ip.split(".")
        if len(parts) == 4 and parts[0] == "100":
            try:
                second = int(parts[1])
                if 64 <= second <= 127:
                    return ip
            except ValueError:
                pass

    if candidates:
        return candidates[0]

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def load_fiber_config() -> dict[str, Any]:
    path = fiber_config_path()
    if not path.exists():
        return {"token": None, "peers": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"token": None, "peers": {}}
        data.setdefault("token", None)
        data.setdefault("peers", {})
        return data
    except Exception:
        return {"token": None, "peers": {}}


def save_fiber_config(data: dict[str, Any]) -> None:
    path = fiber_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def get_local_fiber_token() -> Optional[str]:
    env_tok = os.environ.get("RAIOS_FIBER_TOKEN")
    if env_tok:
        return env_tok
    return load_fiber_config().get("token")


def _direct_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(
    url: str,
    *,
    method: str = "GET",
    token: Optional[str] = None,
    body: Optional[dict[str, Any]] = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, Any], float]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    raw_data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        raw_data = json.dumps(body).encode("utf-8")

    req = urllib.request.Request(url, data=raw_data, headers=headers, method=method)
    t0 = time.monotonic()
    try:
        with _direct_opener().open(req, timeout=timeout) as resp:
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
            payload = json.loads(resp.read().decode("utf-8") or "{}")
            return resp.status, payload, elapsed_ms
    except urllib.error.HTTPError as exc:
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        try:
            detail = json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:
            detail = {"detail": str(exc)}
        return exc.code, detail, elapsed_ms
    except Exception as exc:
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return 0, {"detail": str(exc)}, elapsed_ms


def local_fiber_identity() -> dict[str, Any]:
    cfg = load_region_config(required=False)
    context, _, workloads_ns = get_kube_namespaces()
    k8s_ok = is_available(context=context)
    workload_count = 0
    if k8s_ok:
        res = run_kubectl(
            "get",
            "deployments,statefulsets",
            "-n",
            workloads_ns,
            "-l",
            "app.kubernetes.io/managed-by=raios",
            "-o",
            "json",
            context=context,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            try:
                workload_count = len(json.loads(res.stdout).get("items") or [])
            except json.JSONDecodeError:
                pass

    return {
        "region": cfg["region"]["name"],
        "arch": normalized_arch(),
        "os": platform.system(),
        "mesh_ip": detect_mesh_ip(),
        "kubernetes_ready": k8s_ok,
        "workloads": workload_count,
        "auth_enabled": bool(get_local_fiber_token()),
    }


def fiber_init(*, port: int = 8080, rotate_token: bool = False) -> dict[str, Any]:
    """
    Initialize RAIOS Fiber on this laptop by generating a Zero-Trust bearer token
    and printing the exact command to pair a second laptop (Mac ARM / Windows / Linux)
    over Tailscale, Headscale, or WireGuard.
    """
    data = load_fiber_config()
    if not data.get("token") or rotate_token:
        data["token"] = secrets.token_urlsafe(24)
        save_fiber_config(data)

    ident = local_fiber_identity()
    mesh_ip = ident["mesh_ip"]
    endpoint = f"http://{mesh_ip}:{port}"

    print("\nRAIOS FIBER INITIALIZED (Multi-Laptop Encrypted Mesh)")
    print("------------------------------------------------------------------------")
    print(f"Local Region : {ident['region']} ({ident['os']} / {ident['arch']})")
    print(f"Mesh IP      : {mesh_ip}  (Tailscale / Headscale / LAN)")
    print(f"Fiber Token  : {data['token']}")
    print("\n1. Start Control Plane bound to mesh interface on this laptop:")
    print(f"   raios console --host 0.0.0.0 --port {port}")
    print("\n2. Register this laptop from your second laptop (e.g. Mac ARM / Windows):")
    print(f"   raios fiber peer add {ident['region']} {endpoint} --token {data['token']}\n")
    return {**ident, "endpoint": endpoint, "token": data["token"]}


def fiber_peer_add(region: str, url: str, *, token: str) -> dict[str, Any]:
    region_key = region.strip().lower()
    clean_url = url.strip().rstrip("/")
    if not clean_url.startswith(("http://", "https://")):
        clean_url = f"http://{clean_url}"

    data = load_fiber_config()
    status_code, info, latency_ms = _http_json(f"{clean_url}/fiber/identity", token=token, timeout=6.0)
    peer_entry = {
        "region": region_key,
        "url": clean_url,
        "token": token,
        "arch": info.get("arch", "unknown") if status_code == 200 else "unknown",
        "os": info.get("os", "unknown") if status_code == 200 else "unknown",
        "added_at": datetime.now(timezone.utc).isoformat(),
    }
    data["peers"][region_key] = peer_entry
    save_fiber_config(data)

    if status_code == 200:
        print(
            f"[RAIOS] Fiber peer '{region_key}' connected at {clean_url} "
            f"({peer_entry['os']}/{peer_entry['arch']}, {latency_ms}ms)."
        )
    else:
        print(
            f"[RAIOS] Saved Fiber peer '{region_key}' ({clean_url}), but health probe returned "
            f"{status_code or 'unreachable'}: {info.get('detail', 'offline')}."
        )
    return peer_entry


def fiber_peer_remove(region: str) -> None:
    region_key = region.strip().lower()
    data = load_fiber_config()
    if region_key not in data.get("peers", {}):
        print(f"[RAIOS] Fiber peer '{region_key}' not found.")
        raise typer.Exit(code=1)
    del data["peers"][region_key]
    save_fiber_config(data)
    print(f"[RAIOS] Removed Fiber peer '{region_key}'.")


def fiber_status_data() -> dict[str, Any]:
    local = local_fiber_identity()
    data = load_fiber_config()
    peers_out: list[dict[str, Any]] = []

    for name, peer in sorted((data.get("peers") or {}).items()):
        url = peer["url"].rstrip("/")
        code, info, latency_ms = _http_json(f"{url}/fiber/identity", token=peer.get("token"), timeout=4.0)
        online = code == 200
        peers_out.append(
            {
                "region": name,
                "url": url,
                "state": "Online" if online else "Unreachable",
                "arch": info.get("arch", peer.get("arch", "unknown")) if online else peer.get("arch", "unknown"),
                "os": info.get("os", peer.get("os", "unknown")) if online else peer.get("os", "unknown"),
                "workloads": info.get("workloads", 0) if online else 0,
                "latency_ms": latency_ms if online else None,
                "cross_arch": (info.get("arch") or peer.get("arch")) not in (None, "unknown", local["arch"]),
            }
        )

    return {
        "local": local,
        "peers": peers_out,
    }


def fiber_status() -> None:
    st = fiber_status_data()
    loc = st["local"]
    print("\nRAIOS FIBER — MULTI-LAPTOP FEDERATION STATUS")
    print("--------------------------------------------------------------------------------------")
    print(
        f"Local Region : {loc['region']} ({loc['os']}/{loc['arch']})  |  "
        f"Mesh IP: {loc['mesh_ip']}  |  Workloads: {loc['workloads']}"
    )
    print("--------------------------------------------------------------------------------------")
    peers = st["peers"]
    if not peers:
        print("No peer regions registered yet. Add one with:")
        print("  raios fiber peer add us-west-1 http://100.64.0.11:8080 --token <token>\n")
        return

    print(f"{'Region':<16}{'State':<14}{'OS / Arch':<18}{'Latency':<12}{'Workloads':<11}{'Endpoint'}")
    print("--------------------------------------------------------------------------------------")
    for p in peers:
        lat = f"{p['latency_ms']}ms" if p["latency_ms"] is not None else "-"
        oa = f"{p['os']}/{p['arch']}"
        print(f"{p['region']:<16}{p['state']:<14}{oa:<18}{lat:<12}{p['workloads']:<11}{p['url']}")
    print("")


def fiber_remote_deploy(
    app_name: str,
    *,
    region: str,
    image: Optional[str] = None,
    port: int = 80,
) -> dict[str, Any]:
    """
    Deploy a catalog or custom container application directly onto a remote
    RAIOS Fiber peer region.
    """
    region_key = region.strip().lower()
    data = load_fiber_config()
    peer = (data.get("peers") or {}).get(region_key)
    if not peer:
        print(f"[RAIOS] Fiber peer '{region_key}' not found. Run 'raios fiber status' to check peers.")
        raise typer.Exit(code=1)

    local_arch = normalized_arch()
    peer_arch = peer.get("arch", "unknown")
    if image and peer_arch not in ("unknown", local_arch):
        print(
            f"[RAIOS] Cross-arch note ({local_arch} -> {peer_arch}): ensure custom image '{image}' "
            "is built multi-arch via: docker buildx build --platform linux/amd64,linux/arm64"
        )

    url = f"{peer['url'].rstrip('/')}/fiber/remote-deploy"
    code, resp, elapsed = _http_json(
        url,
        method="POST",
        token=peer.get("token"),
        body={"name": app_name, "image": image, "port": port},
        timeout=60.0,
    )
    if code not in (200, 201):
        print(f"[RAIOS] Remote deploy to '{region_key}' failed ({code}): {resp.get('detail', resp)}")
        raise typer.Exit(code=1)

    print(f"[RAIOS] Deployed '{app_name}' on peer region '{region_key}' ({elapsed}ms).")
    return resp


def fiber_scale(
    app_name: str,
    *,
    replicas: int,
    regions: Optional[list[str]] = None,
) -> dict[str, Any]:
    """
    Horizontally scale an application across multiple federated RAIOS regions
    (local laptop + registered Fiber peer laptops) in a single command.
    """
    if replicas < 0:
        print("[RAIOS] Replicas must be >= 0.")
        raise typer.Exit(code=1)

    from raioscli.control.app import app_scale

    local_region = load_region_config(required=False)["region"]["name"].lower()
    data = load_fiber_config()
    peers = data.get("peers") or {}

    if regions:
        targets = [r.strip().lower() for r in regions if r.strip()]
    else:
        targets = [local_region, *sorted(peers.keys())]

    results: dict[str, str] = {}
    print(f"\n[RAIOS] Multi-region scaling '{app_name}' to {replicas} replica(s) across: {', '.join(targets)}")
    for reg in targets:
        if reg == local_region:
            try:
                app_scale(app_name, replicas=replicas)
                results[reg] = f"scaled to {replicas} (local)"
            except (SystemExit, typer.Exit):
                results[reg] = "failed (local)"
            continue

        peer = peers.get(reg)
        if not peer:
            print(f"  ! Skipping unknown peer region '{reg}'")
            results[reg] = "not found"
            continue

        code, resp, elapsed = _http_json(
            f"{peer['url'].rstrip('/')}/fiber/remote-scale",
            method="POST",
            token=peer.get("token"),
            body={"name": app_name, "replicas": replicas},
            timeout=30.0,
        )
        if code in (200, 201):
            print(f"  + Peer '{reg}' scaled '{app_name}' to {replicas} ({elapsed}ms)")
            results[reg] = f"scaled to {replicas} ({elapsed}ms)"
        else:
            print(f"  ! Peer '{reg}' scale failed ({code}): {resp.get('detail', resp)}")
            results[reg] = f"failed ({code})"

    print("")
    return {"app": app_name, "replicas": replicas, "regions": results}


def fiber_failover(
    app_name: str,
    *,
    to_region: str,
    snapshot_name: Optional[str] = None,
) -> dict[str, Any]:
    """
    Execute live cross-region failover (e.g. Windows amd64 -> Mac ARM64):
    1. Create logical SHA-256 snapshot locally (arch-independent pg_dump / RDB / Floci JSON)
    2. Export portable .tar.gz archive
    3. Stream archive over encrypted RAIOS Fiber mesh with Bearer token auth
    4. Remote region verifies SHA-256 checksums, restores data, and starts the workload
    """
    region_key = to_region.strip().lower()
    data = load_fiber_config()
    peer = (data.get("peers") or {}).get(region_key)
    if not peer:
        print(f"[RAIOS] Fiber peer '{region_key}' not found.")
        raise typer.Exit(code=1)

    t0 = time.monotonic()
    snap_id = snapshot_name or f"failover-{app_name}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    print(f"\n[RAIOS] Starting cross-region failover of '{app_name}' -> '{region_key}'...")
    print("[RAIOS] Step 1/3: Capturing architecture-independent SHA-256 snapshot...")
    snapshot_create(snap_id, overwrite=True)

    with tempfile.TemporaryDirectory() as tmp_dir:
        archive_path = Path(tmp_dir) / f"{snap_id}.tar.gz"
        print("[RAIOS] Step 2/3: Exporting portable backup bundle...")
        snapshot_export(snap_id, out_path=str(archive_path))
        archive_b64 = base64.b64encode(archive_path.read_bytes()).decode("ascii")

    print(f"[RAIOS] Step 3/3: Streaming bundle over RAIOS Fiber to '{region_key}' ({peer['url']})...")
    code, resp, _ = _http_json(
        f"{peer['url'].rstrip('/')}/fiber/receive-backup",
        method="POST",
        token=peer.get("token"),
        body={
            "snapshot_name": snap_id,
            "archive_b64": archive_b64,
            "restore": True,
            "deploy_app": app_name,
        },
        timeout=180.0,
    )
    if code not in (200, 201):
        print(f"[RAIOS] Failover to '{region_key}' failed ({code}): {resp.get('detail', resp)}")
        raise typer.Exit(code=1)

    total_sec = round(time.monotonic() - t0, 1)
    print("\nRAIOS FIBER CROSS-REGION FAILOVER COMPLETE")
    print("------------------------------------------------------------------------")
    print(f"Workload       : {app_name}")
    print(f"Target Region  : {region_key} ({peer['url']})")
    print(f"Snapshot ID    : {snap_id} (SHA-256 verified on target)")
    print(f"Failover Time  : {total_sec}s")
    print("Note           : Logical SQL/RDB/JSON formats ensure seamless amd64 <-> arm64 portability.\n")
    return {
        "workload": app_name,
        "target_region": region_key,
        "snapshot": snap_id,
        "elapsed_seconds": total_sec,
        "remote": resp,
    }
