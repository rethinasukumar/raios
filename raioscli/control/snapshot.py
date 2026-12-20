from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from typing import Any, Optional
import typer

from raioscli.control.aws import FLOCI_RESOURCE_NAME
from raioscli.control.region import get_kube_namespaces, load_region_config
from raioscli.providers.kubernetes import (
    exec_command,
    hidden_subprocess_kwargs,
    is_available,
    namespace_exists,
    restart_statefulset,
    run_kubectl,
)


_SNAP_NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9_]*[a-z0-9])?$")


def snapshots_root() -> Path:
    override = os.environ.get("RAIOS_SNAPSHOT_DIR")
    if override:
        return Path(override)
    return Path.home() / ".raios" / "snapshots"


def validate_snapshot_name(name: str) -> str:
    if not name or len(name) > 64 or not _SNAP_NAME_RE.match(name):
        print(
            "[RAIOS] Invalid snapshot name. Use lowercase letters, numbers, "
            "hyphens, or underscores (max 64 chars), e.g. 'pre-migration'."
        )
        raise typer.Exit(code=1)
    return name


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KiB"
    return f"{size / (1024 * 1024):.1f} MiB"


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _exec_binary(
    target: str,
    command: list[str],
    *,
    namespace: str,
    context: Optional[str],
    container: Optional[str] = None,
    input_bytes: Optional[bytes] = None,
) -> subprocess.CompletedProcess[bytes]:
    cmd = ["kubectl"]
    if context:
        cmd.extend(["--context", context])
    cmd.extend(["exec"])
    if input_bytes is not None:
        cmd.append("-i")
    cmd.extend([target, "-n", namespace])
    if container:
        cmd.extend(["-c", container])
    cmd.append("--")
    cmd.extend(command)

    kwargs: dict[str, Any] = {
        "capture_output": True,
        **hidden_subprocess_kwargs(),
    }
    if input_bytes is not None:
        kwargs["input"] = input_bytes
    else:
        kwargs["stdin"] = subprocess.DEVNULL

    try:
        return subprocess.run(cmd, **kwargs)
    except FileNotFoundError:
        return subprocess.CompletedProcess(args=cmd, returncode=127, stdout=b"", stderr=b"kubectl not found")


def _list_labeled_statefulsets(label: str, *, namespace: str, context: str) -> list[dict[str, Any]]:
    res = run_kubectl(
        "get",
        "statefulsets",
        "-n",
        namespace,
        "-l",
        label,
        "-o",
        "json",
        context=context,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []
    try:
        return json.loads(res.stdout).get("items") or []
    except json.JSONDecodeError:
        return []


def snapshot_create(name: Optional[str] = None, *, overwrite: bool = False) -> Path:
    """
    Create a local point-in-time snapshot of RAIOS persistent services
    (PostgreSQL, FerretDB, Redis, Floci state, and region.yaml) with SHA-256
    checksums in ~/.raios/snapshots/<name>/.
    """
    if not name:
        name = "snap-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    validate_snapshot_name(name)

    context, system_ns, workloads_ns = get_kube_namespaces()
    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes context '{context}' is not reachable.")
        raise typer.Exit(code=1)

    snap_dir = snapshots_root() / name
    if snap_dir.exists():
        if not overwrite:
            print(f"[RAIOS] Snapshot '{name}' already exists (pass --overwrite to replace).")
            raise typer.Exit(code=1)
        shutil.rmtree(snap_dir)
    snap_dir.mkdir(parents=True, exist_ok=True)

    cfg = load_region_config(required=False)
    manifest: dict[str, Any] = {
        "name": name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "region": cfg["region"]["name"],
        "databases": [],
        "docdbs": [],
        "queues": [],
        "floci": False,
        "checksums": {},
    }

    print(f"\n[RAIOS] Creating snapshot '{name}'...")

    # 1. PostgreSQL databases
    if namespace_exists(namespace=workloads_ns, context=context):
        for item in _list_labeled_statefulsets("raios.io/resource-type=database", namespace=workloads_ns, context=context):
            meta = item.get("metadata") or {}
            res_name = meta.get("name", "")
            db_name = (meta.get("labels") or {}).get("raios.io/database") or res_name
            ready = int((item.get("status") or {}).get("readyReplicas", 0))
            if ready < 1:
                print(f"  ! Skipping stopped database '{db_name}'")
                continue
            dump = _exec_binary(
                f"statefulset/{res_name}",
                ["sh", "-c", 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists'],
                namespace=workloads_ns,
                context=context,
            )
            if dump.returncode == 0:
                rel = f"databases/{db_name}.sql"
                out = snap_dir / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(dump.stdout)
                manifest["databases"].append({"name": db_name, "resource": res_name, "file": rel})
                manifest["checksums"][rel] = _sha256_file(out)
                print(f"  + PostgreSQL '{db_name}' ({_format_bytes(out.stat().st_size)})")
            else:
                print(f"  ! Failed to dump PostgreSQL '{db_name}'")

        # 2. FerretDB (DocumentDB) databases
        for item in _list_labeled_statefulsets("raios.io/resource-type=docdb", namespace=workloads_ns, context=context):
            meta = item.get("metadata") or {}
            res_name = meta.get("name", "")
            doc_name = (meta.get("labels") or {}).get("raios.io/docdb") or res_name
            ready = int((item.get("status") or {}).get("readyReplicas", 0))
            if ready < 1:
                print(f"  ! Skipping stopped document DB '{doc_name}'")
                continue
            dump = _exec_binary(
                f"statefulset/{res_name}",
                ["sh", "-c", 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists'],
                namespace=workloads_ns,
                context=context,
                container="postgres",
            )
            if dump.returncode == 0:
                rel = f"docdbs/{doc_name}.sql"
                out = snap_dir / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(dump.stdout)
                manifest["docdbs"].append({"name": doc_name, "resource": res_name, "file": rel})
                manifest["checksums"][rel] = _sha256_file(out)
                print(f"  + FerretDB '{doc_name}' ({_format_bytes(out.stat().st_size)})")
            else:
                print(f"  ! Failed to dump FerretDB '{doc_name}'")

        # 3. Redis queues
        for item in _list_labeled_statefulsets("raios.io/resource-type=queue", namespace=workloads_ns, context=context):
            meta = item.get("metadata") or {}
            res_name = meta.get("name", "")
            q_name = (meta.get("labels") or {}).get("raios.io/queue") or res_name
            ready = int((item.get("status") or {}).get("readyReplicas", 0))
            if ready < 1:
                print(f"  ! Skipping stopped queue '{q_name}'")
                continue
            exec_command(
                f"statefulset/{res_name}",
                ["sh", "-c", 'redis-cli -a "$REDIS_PASSWORD" SAVE >/dev/null 2>&1 || true'],
                namespace=workloads_ns,
                context=context,
            )
            rdb = _exec_binary(
                f"statefulset/{res_name}",
                ["sh", "-c", "cat /data/dump.rdb"],
                namespace=workloads_ns,
                context=context,
            )
            if rdb.returncode == 0 and rdb.stdout:
                rel = f"queues/{q_name}.rdb"
                out = snap_dir / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(rdb.stdout)
                manifest["queues"].append({"name": q_name, "resource": res_name, "file": rel})
                manifest["checksums"][rel] = _sha256_file(out)
                print(f"  + Redis queue '{q_name}' ({_format_bytes(out.stat().st_size)})")

    # 4. Floci persistent /app/data
    if namespace_exists(namespace=system_ns, context=context):
        floci_check = run_kubectl(
            "get",
            "deployment",
            FLOCI_RESOURCE_NAME,
            "-n",
            system_ns,
            context=context,
        )
        if floci_check.returncode == 0:
            arc = _exec_binary(
                f"deployment/{FLOCI_RESOURCE_NAME}",
                ["sh", "-c", "tar -czf - -C /app data 2>/dev/null"],
                namespace=system_ns,
                context=context,
                container="floci",
            )
            if arc.returncode == 0 and arc.stdout:
                rel = "floci/data.tar.gz"
                out = snap_dir / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(arc.stdout)
                manifest["floci"] = True
                manifest["checksums"][rel] = _sha256_file(out)
                print(f"  + Floci multi-cloud state ({_format_bytes(out.stat().st_size)})")

    # 5. region.yaml config (if present in CWD)
    region_file = Path("region.yaml")
    if region_file.exists():
        rel = "config/region.yaml"
        out = snap_dir / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(region_file, out)
        manifest["checksums"][rel] = _sha256_file(out)

    (snap_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    total_size = _format_bytes(_dir_size(snap_dir))
    print(f"\n[RAIOS] Snapshot ready : {name} ({total_size})")
    print(f"[RAIOS] Location       : {snap_dir}")
    print(f"[RAIOS] Export backup  : raios snapshot export {name}\n")
    return snap_dir


def snapshot_list() -> None:
    root = snapshots_root()
    print("\nRAIOS SNAPSHOTS & BACKUPS")
    print("----------------------------------------------------------------------------------")
    if not root.exists():
        print("No snapshots found. Create one with: raios snapshot create pre-migration\n")
        return

    entries = sorted([p for p in root.iterdir() if p.is_dir() and (p / "manifest.json").exists()])
    if not entries:
        print("No snapshots found. Create one with: raios snapshot create pre-migration\n")
        return

    print(f"{'Name':<24}{'Created (UTC)':<22}{'Size':<12}{'Contents'}")
    print("----------------------------------------------------------------------------------")
    for snap in entries:
        try:
            m = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
        except Exception:
            continue
        created = str(m.get("created_at", ""))[:19].replace("T", " ")
        size = _format_bytes(_dir_size(snap))
        parts = []
        if m.get("databases"):
            parts.append(f"db:{len(m['databases'])}")
        if m.get("docdbs"):
            parts.append(f"docdb:{len(m['docdbs'])}")
        if m.get("queues"):
            parts.append(f"queue:{len(m['queues'])}")
        if m.get("floci"):
            parts.append("floci")
        contents = ", ".join(parts) if parts else "config-only"
        print(f"{snap.name:<24}{created:<22}{size:<12}{contents}")
    print("")


def _verify_manifest_checksums(snap_dir: Path, manifest: dict[str, Any]) -> None:
    for rel, expected in (manifest.get("checksums") or {}).items():
        target = snap_dir / rel
        if not target.exists():
            print(f"[RAIOS] Snapshot integrity error: missing file '{rel}'.")
            raise typer.Exit(code=1)
        actual = _sha256_file(target)
        if actual != expected:
            print(f"[RAIOS] Snapshot checksum mismatch for '{rel}'.")
            raise typer.Exit(code=1)


def snapshot_restore(name: str) -> None:
    """
    Verify SHA-256 checksums and restore PostgreSQL, FerretDB, Redis, and Floci
    data from a saved snapshot into the active RAIOS region.
    """
    validate_snapshot_name(name)
    snap_dir = snapshots_root() / name
    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.exists():
        print(f"[RAIOS] Snapshot '{name}' not found in {snapshots_root()}.")
        raise typer.Exit(code=1)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    _verify_manifest_checksums(snap_dir, manifest)

    context, system_ns, workloads_ns = get_kube_namespaces()
    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes context '{context}' is not reachable.")
        raise typer.Exit(code=1)

    print(f"\n[RAIOS] Restoring snapshot '{name}' (checksums verified)...")

    # 1. PostgreSQL
    for entry in manifest.get("databases") or []:
        res_name = entry["resource"]
        sql_bytes = (snap_dir / entry["file"]).read_bytes()
        res = _exec_binary(
            f"statefulset/{res_name}",
            ["sh", "-c", 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null'],
            namespace=workloads_ns,
            context=context,
            input_bytes=sql_bytes,
        )
        if res.returncode == 0:
            print(f"  + Restored PostgreSQL '{entry['name']}'")
        else:
            print(f"  ! Failed to restore PostgreSQL '{entry['name']}' (ensure 'raios db create {entry['name']}' exists)")

    # 2. FerretDB
    for entry in manifest.get("docdbs") or []:
        res_name = entry["resource"]
        sql_bytes = (snap_dir / entry["file"]).read_bytes()
        res = _exec_binary(
            f"statefulset/{res_name}",
            ["sh", "-c", 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null'],
            namespace=workloads_ns,
            context=context,
            container="postgres",
            input_bytes=sql_bytes,
        )
        if res.returncode == 0:
            print(f"  + Restored FerretDB '{entry['name']}'")
        else:
            print(f"  ! Failed to restore FerretDB '{entry['name']}' (ensure 'raios docdb create {entry['name']}' exists)")

    # 3. Redis queues
    for entry in manifest.get("queues") or []:
        res_name = entry["resource"]
        rdb_bytes = (snap_dir / entry["file"]).read_bytes()
        res = _exec_binary(
            f"statefulset/{res_name}",
            ["sh", "-c", "cat > /data/dump.rdb"],
            namespace=workloads_ns,
            context=context,
            input_bytes=rdb_bytes,
        )
        if res.returncode == 0:
            restart_statefulset(res_name, namespace=workloads_ns, context=context)
            print(f"  + Restored Redis queue '{entry['name']}' (restarting pod to reload RDB)")
        else:
            print(f"  ! Failed to restore Redis queue '{entry['name']}'")

    # 4. Floci
    if manifest.get("floci") and (snap_dir / "floci/data.tar.gz").exists():
        arc_bytes = (snap_dir / "floci/data.tar.gz").read_bytes()
        res = _exec_binary(
            f"deployment/{FLOCI_RESOURCE_NAME}",
            ["sh", "-c", "tar -xzf - -C /app"],
            namespace=system_ns,
            context=context,
            container="floci",
            input_bytes=arc_bytes,
        )
        if res.returncode == 0:
            run_kubectl(
                "rollout",
                "restart",
                f"deployment/{FLOCI_RESOURCE_NAME}",
                "-n",
                system_ns,
                context=context,
            )
            print("  + Restored Floci multi-cloud state (restarting Floci to reload)")
        else:
            print("  ! Failed to restore Floci state (ensure 'raios aws enable' is running)")

    print(f"\n[RAIOS] Snapshot '{name}' restore complete.\n")


def snapshot_export(name: str, *, out_path: Optional[str] = None) -> Path:
    """
    Package a snapshot directory into a single portable .tar.gz backup archive.
    """
    validate_snapshot_name(name)
    snap_dir = snapshots_root() / name
    if not (snap_dir / "manifest.json").exists():
        print(f"[RAIOS] Snapshot '{name}' not found.")
        raise typer.Exit(code=1)

    dest = Path(out_path) if out_path else Path(f"{name}.tar.gz")
    dest.parent.mkdir(parents=True, exist_ok=True)

    with tarfile.open(dest, "w:gz") as tar:
        for file_path in sorted(snap_dir.rglob("*")):
            if file_path.is_file():
                tar.add(file_path, arcname=file_path.relative_to(snap_dir).as_posix())

    digest = _sha256_file(dest)
    print(f"[RAIOS] Backup exported : {dest} ({_format_bytes(dest.stat().st_size)})")
    print(f"[RAIOS] SHA-256         : {digest}")
    return dest


def snapshot_import(archive_path: str, *, name: Optional[str] = None, overwrite: bool = False) -> Path:
    """
    Import a portable .tar.gz backup archive into ~/.raios/snapshots/<name>/
    and verify its internal SHA-256 manifest checksums.
    """
    src = Path(archive_path)
    if not src.exists():
        print(f"[RAIOS] Archive not found: {src}")
        raise typer.Exit(code=1)

    if not name:
        stem = src.name
        if stem.endswith(".tar.gz"):
            stem = stem[:-7]
        elif stem.endswith(".tgz"):
            stem = stem[:-4]
        name = stem
    validate_snapshot_name(name)

    snap_dir = snapshots_root() / name
    if snap_dir.exists():
        if not overwrite:
            print(f"[RAIOS] Snapshot '{name}' already exists (pass --overwrite to replace).")
            raise typer.Exit(code=1)
        shutil.rmtree(snap_dir)
    snap_dir.mkdir(parents=True, exist_ok=True)

    with tarfile.open(src, "r:gz") as tar:
        for member in tar.getmembers():
            member_path = Path(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                shutil.rmtree(snap_dir, ignore_errors=True)
                print(f"[RAIOS] Unsafe path in backup archive: {member.name}")
                raise typer.Exit(code=1)
        tar.extractall(snap_dir, filter="data")

    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.exists():
        shutil.rmtree(snap_dir, ignore_errors=True)
        print("[RAIOS] Invalid backup archive: missing manifest.json.")
        raise typer.Exit(code=1)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    _verify_manifest_checksums(snap_dir, manifest)

    print(f"[RAIOS] Backup imported : {name} ({_format_bytes(_dir_size(snap_dir))})")
    print(f"[RAIOS] Next step       : raios snapshot restore {name}")
    return snap_dir


def snapshot_show(name: str, *, as_json: bool = False) -> dict[str, Any]:
    """
    Display detailed manifest metadata, captured artifacts, sizes, and SHA-256
    checksums for a saved snapshot.
    """
    validate_snapshot_name(name)
    snap_dir = snapshots_root() / name
    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.exists():
        print(f"[RAIOS] Snapshot '{name}' not found.")
        raise typer.Exit(code=1)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = []
    for rel, digest in (manifest.get("checksums") or {}).items():
        fp = snap_dir / rel
        files.append(
            {
                "file": rel,
                "exists": fp.exists(),
                "size": _format_bytes(fp.stat().st_size) if fp.exists() else "missing",
                "sha256": digest,
            }
        )

    payload = {
        "name": name,
        "region": manifest.get("region"),
        "created_at": manifest.get("created_at"),
        "location": str(snap_dir),
        "total_size": _format_bytes(_dir_size(snap_dir)),
        "databases": [d["name"] for d in (manifest.get("databases") or [])],
        "docdbs": [d["name"] for d in (manifest.get("docdbs") or [])],
        "queues": [q["name"] for q in (manifest.get("queues") or [])],
        "floci": bool(manifest.get("floci")),
        "files": files,
    }

    if as_json:
        print(json.dumps(payload, indent=2))
        return payload

    print(f"\nRAIOS SNAPSHOT DETAILS ({name})")
    print("------------------------------------------------------------------------")
    print(f"Region       : {payload['region']}")
    print(f"Created (UTC): {payload['created_at']}")
    print(f"Total Size   : {payload['total_size']}")
    print(f"Location     : {payload['location']}")
    print(f"PostgreSQL   : {', '.join(payload['databases']) or 'none'}")
    print(f"FerretDB     : {', '.join(payload['docdbs']) or 'none'}")
    print(f"Redis Queues : {', '.join(payload['queues']) or 'none'}")
    print(f"Floci State  : {'included' if payload['floci'] else 'none'}")
    print("\nArtifacts & SHA-256 Checksums:")
    for f in files:
        print(f"  - {f['file']:<32} {f['size']:<10} {f['sha256'][:16]}...")
    print("")
    return payload


def snapshot_delete(name: str) -> None:
    validate_snapshot_name(name)
    snap_dir = snapshots_root() / name
    if not snap_dir.exists():
        print(f"[RAIOS] Snapshot '{name}' not found.")
        raise typer.Exit(code=1)
    shutil.rmtree(snap_dir)
    print(f"[RAIOS] Deleted snapshot '{name}'.")
