import json
from typing import Any
import typer

from raioscli.control.console_daemon import (
    CONSOLE_HOST,
    CONSOLE_PORT,
    start_console_background,
    stop_console_background,
)
from raioscli.control.region import load_region_config
from raioscli.providers.kubernetes import (
    is_available,
    namespace_exists,
    run_kubectl,
    wait_for_rollout,
    wait_for_statefulset_rollout,
)


MANAGED_SELECTOR = "app.kubernetes.io/managed-by=raios"
PRE_STOP_REPLICAS_ANN = "raios.io/pre-stop-replicas"
PRE_STOP_SUSPENDED_ANN = "raios.io/pre-stop-suspended"


def _list_items(kind: str, *, namespace: str, context: str, selector: str = MANAGED_SELECTOR) -> list[dict[str, Any]]:
    args = ["get", kind, "-n", namespace, "-o", "json"]
    if selector:
        args.extend(["-l", selector])
    res = run_kubectl(*args, context=context)
    if res.returncode != 0 or not res.stdout.strip():
        return []
    try:
        return json.loads(res.stdout).get("items") or []
    except json.JSONDecodeError:
        return []


def _count_pvcs(namespaces: tuple[str, ...], *, context: str) -> int:
    total = 0
    for ns in namespaces:
        if not namespace_exists(namespace=ns, context=context):
            continue
        total += len(_list_items("pvc", namespace=ns, context=context, selector=""))
    return total


def _scale_workload(kind: str, name: str, replicas: int, *, namespace: str, context: str) -> bool:
    res = run_kubectl(
        "scale",
        f"{kind}/{name}",
        f"--replicas={replicas}",
        "-n",
        namespace,
        context=context,
    )
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        return False
    return True


def _annotate(kind: str, name: str, annotation: str, *, namespace: str, context: str) -> None:
    run_kubectl(
        "annotate",
        f"{kind}/{name}",
        annotation,
        "--overwrite",
        "-n",
        namespace,
        context=context,
    )


def _patch_cronjob_suspend(name: str, suspend: bool, *, namespace: str, context: str) -> bool:
    patch = json.dumps({"spec": {"suspend": suspend}})
    res = run_kubectl(
        "patch",
        "cronjob",
        name,
        "-n",
        namespace,
        "--type=merge",
        "-p",
        patch,
        context=context,
    )
    return res.returncode == 0


def region_stop(filename: str = "region.yaml", *, stop_console: bool = True) -> None:
    """
    Gracefully hibernate the RAIOS region by scaling all managed Deployments and
    StatefulSets to 0 replicas and suspending CronJobs, while preserving 100% of
    PersistentVolumeClaims (PVCs), Secrets, Services, and workload definitions.
    """
    cfg = load_region_config(filename, required=False)
    region_name = cfg["region"]["name"]
    context = cfg["kubernetes"]["context"]
    system_ns = cfg["kubernetes"]["system_namespace"]
    workloads_ns = cfg["kubernetes"]["workloads_namespace"]

    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes context '{context}' is not reachable.")
        raise typer.Exit(code=1)

    print(f"\n[RAIOS] Stopping region '{region_name}' (preserving all persistent PVCs)...")

    stopped_count = 0
    suspended_crons = 0

    # Stop workloads_ns first (apps before databases, then system_ns)
    order = (
        (workloads_ns, "deployment"),
        (workloads_ns, "statefulset"),
        (system_ns, "deployment"),
        (system_ns, "statefulset"),
    )

    for ns, kind in order:
        if not namespace_exists(namespace=ns, context=context):
            continue
        for item in _list_items(kind, namespace=ns, context=context):
            meta = item.get("metadata") or {}
            name = meta.get("name", "")
            replicas = int((item.get("spec") or {}).get("replicas", 0))
            if not name or replicas <= 0:
                continue

            _annotate(kind, name, f"{PRE_STOP_REPLICAS_ANN}={replicas}", namespace=ns, context=context)
            if _scale_workload(kind, name, 0, namespace=ns, context=context):
                print(f"  - Stopped {kind}/{name} in {ns} (saved replicas={replicas})")
                stopped_count += 1

    # Suspend managed CronJobs so scheduled jobs don't fire while region is stopped
    for ns in (workloads_ns, system_ns):
        if not namespace_exists(namespace=ns, context=context):
            continue
        for item in _list_items("cronjob", namespace=ns, context=context):
            meta = item.get("metadata") or {}
            name = meta.get("name", "")
            is_suspended = bool((item.get("spec") or {}).get("suspend", False))
            if not name or is_suspended:
                continue
            _annotate("cronjob", name, f"{PRE_STOP_SUSPENDED_ANN}=false", namespace=ns, context=context)
            if _patch_cronjob_suspend(name, True, namespace=ns, context=context):
                print(f"  - Suspended cronjob/{name} in {ns}")
                suspended_crons += 1

    if stop_console and stop_console_background():
        print("  - Stopped background Web Console")

    pvc_count = _count_pvcs((workloads_ns, system_ns), context=context)
    print(
        f"\n[RAIOS] Region '{region_name}' stopped "
        f"({stopped_count} workload(s) scaled to 0, {suspended_crons} cronjob(s) suspended)."
    )
    print(f"[RAIOS] Persistent Data : {pvc_count} PVC(s) preserved intact.")
    print("[RAIOS] Next step       : run 'raios region start' to resume with all data intact.\n")


def region_start(
    filename: str = "region.yaml",
    *,
    wait: bool = True,
    timeout: str = "180s",
    with_console: bool = True,
    console_port: int = CONSOLE_PORT,
    all_workloads: bool = False,
) -> None:
    """
    Wake a stopped RAIOS region by restoring managed Deployments, StatefulSets,
    and CronJobs to their pre-stop replica counts and reattaching existing PVCs.
    """
    cfg = load_region_config(filename, required=False)
    region_name = cfg["region"]["name"]
    context = cfg["kubernetes"]["context"]
    system_ns = cfg["kubernetes"]["system_namespace"]
    workloads_ns = cfg["kubernetes"]["workloads_namespace"]

    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes context '{context}' is not reachable.")
        raise typer.Exit(code=1)

    print(f"\n[RAIOS] Starting region '{region_name}' (reattaching persistent PVCs)...")

    started: list[tuple[str, str, str]] = []  # (ns, kind, name)
    resumed_crons = 0

    # Start dependencies first: system_ns (Floci) -> statefulsets (DB/FerretDB/Redis/S3) -> deployments (Apps)
    order = (
        (system_ns, "statefulset"),
        (system_ns, "deployment"),
        (workloads_ns, "statefulset"),
        (workloads_ns, "deployment"),
    )

    for ns, kind in order:
        if not namespace_exists(namespace=ns, context=context):
            continue
        for item in _list_items(kind, namespace=ns, context=context):
            meta = item.get("metadata") or {}
            name = meta.get("name", "")
            annotations = meta.get("annotations") or {}
            current_replicas = int((item.get("spec") or {}).get("replicas", 0))
            saved = annotations.get(PRE_STOP_REPLICAS_ANN)

            target_replicas: int | None = None
            if saved is not None:
                try:
                    target_replicas = max(1, int(saved))
                except ValueError:
                    target_replicas = 1
            elif all_workloads and current_replicas == 0:
                target_replicas = 1

            if target_replicas is None:
                continue

            if _scale_workload(kind, name, target_replicas, namespace=ns, context=context):
                if saved is not None:
                    _annotate(kind, name, f"{PRE_STOP_REPLICAS_ANN}-", namespace=ns, context=context)
                print(f"  - Started {kind}/{name} in {ns} (replicas={target_replicas})")
                started.append((ns, kind, name))

    # Resume CronJobs that were suspended by region stop
    for ns in (workloads_ns, system_ns):
        if not namespace_exists(namespace=ns, context=context):
            continue
        for item in _list_items("cronjob", namespace=ns, context=context):
            meta = item.get("metadata") or {}
            name = meta.get("name", "")
            annotations = meta.get("annotations") or {}
            if annotations.get(PRE_STOP_SUSPENDED_ANN) == "false":
                if _patch_cronjob_suspend(name, False, namespace=ns, context=context):
                    _annotate("cronjob", name, f"{PRE_STOP_SUSPENDED_ANN}-", namespace=ns, context=context)
                    print(f"  - Resumed cronjob/{name} in {ns}")
                    resumed_crons += 1

    if wait and started:
        print("[RAIOS] Waiting for workloads to become ready...")
        for ns, kind, name in started:
            if kind == "statefulset":
                res = wait_for_statefulset_rollout(name, namespace=ns, context=context, timeout=timeout)
            else:
                res = wait_for_rollout(name, namespace=ns, context=context, timeout=timeout)
            if res.returncode != 0:
                print(f"[RAIOS] Warning: {kind}/{name} in {ns} did not finish rollout within {timeout}.")

    console_ready = False
    if with_console:
        console_ready = start_console_background(host=CONSOLE_HOST, port=console_port)

    pvc_count = _count_pvcs((workloads_ns, system_ns), context=context)
    print(
        f"\n[RAIOS] Region '{region_name}' started "
        f"({len(started)} workload(s) started, {resumed_crons} cronjob(s) resumed)."
    )
    print(f"[RAIOS] Persistent Data : {pvc_count} PVC(s) attached.")
    if with_console:
        if console_ready:
            print(f"[RAIOS] Web Console     : http://{CONSOLE_HOST}:{console_port}/console")
        else:
            print(f"[RAIOS] Web Console     : start manually with 'raios console --port {console_port}'")
    print("")


def region_restart(
    filename: str = "region.yaml",
    *,
    wait: bool = True,
    timeout: str = "180s",
    with_console: bool = True,
    console_port: int = CONSOLE_PORT,
) -> None:
    """
    Restart all RAIOS-managed workloads in dependency order while keeping all
    PersistentVolumeClaims (PVCs) and stored data intact.
    """
    cfg = load_region_config(filename, required=False)
    region_name = cfg["region"]["name"]
    context = cfg["kubernetes"]["context"]
    system_ns = cfg["kubernetes"]["system_namespace"]
    workloads_ns = cfg["kubernetes"]["workloads_namespace"]

    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes context '{context}' is not reachable.")
        raise typer.Exit(code=1)

    print(f"\n[RAIOS] Restarting region '{region_name}' (preserving all persistent PVCs)...")

    restarted: list[tuple[str, str, str]] = []
    had_stopped = False

    order = (
        (system_ns, "statefulset"),
        (system_ns, "deployment"),
        (workloads_ns, "statefulset"),
        (workloads_ns, "deployment"),
    )

    for ns, kind in order:
        if not namespace_exists(namespace=ns, context=context):
            continue
        for item in _list_items(kind, namespace=ns, context=context):
            meta = item.get("metadata") or {}
            name = meta.get("name", "")
            annotations = meta.get("annotations") or {}
            replicas = int((item.get("spec") or {}).get("replicas", 0))

            if replicas <= 0:
                if annotations.get(PRE_STOP_REPLICAS_ANN) is not None:
                    had_stopped = True
                continue

            res = run_kubectl(
                "rollout",
                "restart",
                f"{kind}/{name}",
                "-n",
                ns,
                context=context,
            )
            if res.returncode == 0:
                print(f"  - Restarting {kind}/{name} in {ns}")
                restarted.append((ns, kind, name))

    if had_stopped:
        region_start(
            filename,
            wait=wait,
            timeout=timeout,
            with_console=False,
            console_port=console_port,
        )

    if wait and restarted:
        print("[RAIOS] Waiting for restarted workloads to become ready...")
        for ns, kind, name in restarted:
            if kind == "statefulset":
                res = wait_for_statefulset_rollout(name, namespace=ns, context=context, timeout=timeout)
            else:
                res = wait_for_rollout(name, namespace=ns, context=context, timeout=timeout)
            if res.returncode != 0:
                print(f"[RAIOS] Warning: {kind}/{name} in {ns} did not finish rollout within {timeout}.")

    if with_console:
        stop_console_background()
        if start_console_background(host=CONSOLE_HOST, port=console_port):
            print(f"[RAIOS] Web Console     : http://{CONSOLE_HOST}:{console_port}/console")

    pvc_count = _count_pvcs((workloads_ns, system_ns), context=context)
    print(f"\n[RAIOS] Region '{region_name}' restarted ({len(restarted)} workload(s), {pvc_count} PVC(s) preserved).\n")
