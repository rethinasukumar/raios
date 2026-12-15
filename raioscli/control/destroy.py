import typer

from raioscli.control.console_daemon import stop_console_background
from raioscli.control.region import load_region_config
from raioscli.providers.kubernetes import (
    cleanup_managed_resources,
    delete_namespace,
    is_available,
    namespace_exists,
)


def region_destroy(
    filename: str = "region.yaml",
    *,
    delete_data: bool = False,
) -> None:
    """
    Remove RAIOS-managed platform resources.
    Preserves PVCs and persistent data by default unless delete_data=True.
    """
    cfg = load_region_config(filename, required=False)
    region_name = cfg["region"]["name"]
    context = cfg["kubernetes"]["context"]
    system_ns = cfg["kubernetes"]["system_namespace"]
    workloads_ns = cfg["kubernetes"]["workloads_namespace"]

    if stop_console_background():
        print("[RAIOS] Stopped background Console UI.")

    print()
    if delete_data:
        print(f"[RAIOS] Destroying region '{region_name}' including persistent data (--delete-data)...")
    else:
        print(f"[RAIOS] Cleaning up region '{region_name}' (preserving persistent PVCs; pass --delete-data to wipe)...")

    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes context '{context}' is not reachable.")
        raise typer.Exit(code=1)

    for ns in (workloads_ns, system_ns):
        if not namespace_exists(namespace=ns, context=context):
            continue

        if delete_data:
            result = delete_namespace(namespace=ns, context=context)
        else:
            result = cleanup_managed_resources(namespace=ns, context=context)

        if result.stdout:
            print(result.stdout.strip())

        if result.returncode != 0:
            if result.stderr:
                print(result.stderr.strip())
            raise typer.Exit(code=1)

    if stop_console_background():
        print("[RAIOS] Stopped background Console UI.")

    print()
    if delete_data:
        print(f"[RAIOS] Region '{region_name}' and persistent data destroyed.")
    else:
        print(f"[RAIOS] Region '{region_name}' resources cleaned up (PVCs preserved).")
