# raioscli/main.py

from importlib.metadata import PackageNotFoundError, version as pkg_version
import os
from typing import Optional
import typer

from raioscli.core.commands import (
    handle_storageb,
    handle_storageo,
)
from raioscli.control.ai import (
    DEFAULT_AI_BACKEND,
    OLLAMA_IMAGE,
    ai_chat,
    ai_disable,
    ai_enable,
    ai_endpoint,
    ai_models,
    ai_pull,
    ai_status,
)
from raioscli.control.app import (
    app_delete,
    app_deploy,
    app_list,
    app_logs,
    app_restart,
    app_scale,
    app_shell,
    app_status,
)
from raioscli.control.autoscale import (
    autoscale_delete,
    autoscale_list,
    autoscale_set,
)
from raioscli.control.aws import (
    FLOCI_IMAGE,
    aws_disable,
    aws_enable,
    aws_endpoint,
    aws_services,
    aws_status,
    start_floci_port_forward,
    stop_floci_port_forward,
)
from raioscli.control.function import (
    DEFAULT_HANDLER,
    DEFAULT_RUNTIME,
    function_delete,
    function_deploy,
    function_invoke,
    function_list,
    function_logs,
    function_status,
)
from raioscli.control.job import (
    DEFAULT_JOB_IMAGE,
    job_create,
    job_delete,
    job_list,
    job_logs,
    job_run,
    job_schedule,
    job_status,
)
from raioscli.control.compute import (
    compute_create,
    compute_delete,
    compute_ssh,
    compute_start,
    compute_stop,
)
from raioscli.control.db import (
    db_connect,
    db_create,
    db_credentials,
    db_delete,
    db_insights,
    db_list,
    db_logs,
    db_restart,
    db_status,
)
from raioscli.control.docdb import (
    docdb_connect,
    docdb_create,
    docdb_credentials,
    docdb_delete,
    docdb_insights,
    docdb_list,
    docdb_logs,
    docdb_restart,
    docdb_status,
)
from raioscli.control.queue import (
    queue_create,
    queue_credentials,
    queue_delete,
    queue_list,
    queue_logs,
    queue_receive,
    queue_restart,
    queue_send,
    queue_status,
)
from raioscli.control.storage import (
    storage_create,
    storage_credentials,
    storage_delete,
    storage_endpoint,
    storage_get,
    storage_list,
    storage_objects,
    storage_put,
    storage_rm,
    storage_status,
)
from raioscli.control.volume import (
    volume_create,
    volume_delete,
    volume_list,
    volume_status,
)
from raioscli.control.deploy import deploy_region
from raioscli.control.destroy import region_destroy
from raioscli.control.diagnose import DEFAULT_DIAGNOSE_MODEL, diagnose_workload
from raioscli.control.doctor import doctor as run_doctor
from raioscli.control.fiber import (
    fiber_failover,
    fiber_init,
    fiber_peer_add,
    fiber_peer_remove,
    fiber_remote_deploy,
    fiber_scale,
    fiber_status,
)
from raioscli.control.iam import (
    iam_role_assign,
    iam_role_create,
    iam_role_delete,
    iam_role_list,
    iam_user_create,
    iam_user_delete,
    iam_user_list,
)
from raioscli.control.ingress import (
    INGRESS_DEFAULT_PORT,
    ingress_delete,
    ingress_disable,
    ingress_enable,
    ingress_expose,
    ingress_list,
)
from raioscli.control.lakehouse import (
    lakehouse_query,
    lakehouse_status,
    lakehouse_tables,
)
from raioscli.control.lifecycle import region_restart, region_start, region_stop
from raioscli.control.metrics import (
    metrics_disable,
    metrics_enable,
    metrics_show,
    metrics_status,
)
from raioscli.control.snapshot import (
    snapshot_create,
    snapshot_delete,
    snapshot_export,
    snapshot_import,
    snapshot_list,
    snapshot_restore,
    snapshot_show,
)
from raioscli.control.multicloud import (
    cloud_disable,
    cloud_enable,
    cloud_endpoint,
    cloud_services,
    cloud_status,
)
from raioscli.control.network import sg_allow, sg_delete, sg_list
from raioscli.control.node import (
    node_list,
    node_show,
    node_status,
)
from raioscli.control.region import (
    init_region,
    show_region,
)
from raioscli.control.registry import (
    REGISTRY_PORT,
    registry_disable,
    registry_enable,
    registry_list,
)
from raioscli.control.status import region_status
from raioscli.control.visibility import (
    compute_list,
    node_workloads,
    unified_logs,
    workload_events,
    workload_show,
)
from raioscli.control.ztrust import (
    landing_zone_deploy,
    landing_zone_destroy,
    landing_zone_status,
    vpc_create,
    vpc_delete,
    ztrust_audit,
    ztrust_check,
)


app = typer.Typer(
    help="RAIOS - Local Developer Cloud on Docker Desktop Kubernetes",
    no_args_is_help=True,
)

region_app = typer.Typer(
    help="Manage the local RAIOS region on Docker Desktop Kubernetes.",
    no_args_is_help=True,
)
node_app = typer.Typer(
    help="Inspect Kubernetes nodes in the RAIOS region.",
    no_args_is_help=True,
)
workload_app = typer.Typer(
    help="Deploy and manage Kubernetes applications in the RAIOS region.",
    no_args_is_help=True,
)
db_app = typer.Typer(
    help="Manage persistent SQL databases (PostgreSQL 16 / MySQL-MariaDB 11.4) in the RAIOS region.",
    no_args_is_help=True,
)
lakehouse_app = typer.Typer(
    help="RAIOS Lakehouse: In-process DuckDB SQL analytics over Silo S3 (0 MiB extra K8s RAM).",
    no_args_is_help=True,
)
docdb_app = typer.Typer(
    help="Manage MongoDB-compatible FerretDB document databases in the RAIOS region.",
    no_args_is_help=True,
)
queue_app = typer.Typer(
    help="Manage Redis-backed message queues in the RAIOS region.",
    no_args_is_help=True,
)
volume_app = typer.Typer(
    help="Manage persistent Kubernetes volumes (PVCs) in the RAIOS region.",
    no_args_is_help=True,
)
snapshot_app = typer.Typer(
    help="Create, restore, export, and import point-in-time snapshots & backups.",
    no_args_is_help=True,
)
metrics_app = typer.Typer(
    help="Ultra-thin cluster and workload CPU/RAM metrics (metrics-server).",
    no_args_is_help=True,
)
ingress_app = typer.Typer(
    help="Local Ingress & DNS (*.localhost / *.127.0.0.1.nip.io / *.raios.local) via Caddy.",
    no_args_is_help=True,
)
ztrust_app = typer.Typer(
    help="RAIOS ZTrust: Zero-Trust IAM, Policy Checks, Security Audit, and dev/prod Landing Zone.",
    no_args_is_help=True,
)
lz_app = typer.Typer(
    help="Manage isolated dev/prod Landing Zone namespaces (PSS, NetworkPolicies, Quotas, RBAC).",
    no_args_is_help=True,
)
ztrust_app.add_typer(lz_app, name="landing-zone")
sg_app = typer.Typer(
    help="Manage AWS-style VPC & Security Group NetworkPolicy rules.",
    no_args_is_help=True,
)
iam_app = typer.Typer(
    help="RAIOS IAM: create users and assign least-privilege Kubernetes RBAC roles.",
    no_args_is_help=True,
)
iam_user_app = typer.Typer(
    help="Create, list, and delete RAIOS IAM users.",
    no_args_is_help=True,
)
iam_role_app = typer.Typer(
    help="Assign scoped RBAC roles to RAIOS IAM users.",
    no_args_is_help=True,
)
iam_app.add_typer(iam_user_app, name="user")
iam_app.add_typer(iam_role_app, name="role")
fiber_app = typer.Typer(
    help="RAIOS Fiber: Multi-laptop WireGuard/Tailscale/Headscale federation & cross-arch failover.",
    no_args_is_help=True,
)
fiber_peer_app = typer.Typer(
    help="Register, list, and remove remote RAIOS Fiber peer regions.",
    no_args_is_help=True,
)
fiber_app.add_typer(fiber_peer_app, name="peer")
autoscale_app = typer.Typer(
    help="Horizontal Pod Autoscaling (HPA / Compute ASG) powered by metrics-server.",
    no_args_is_help=True,
)
registry_app = typer.Typer(
    help="Private OCI Container Registry (AWS ECR / GCP Artifact Registry / Azure ACR equivalent).",
    no_args_is_help=True,
)
storage_app = typer.Typer(
    help="Manage S3-compatible MinIO object storage buckets and objects.",
    no_args_is_help=True,
)
job_app = typer.Typer(
    help="Run one-time Kubernetes Jobs and scheduled CronJobs.",
    no_args_is_help=True,
)
aws_app = typer.Typer(
    help="Manage Floci AWS-compatible local endpoints and RDS gateway.",
    no_args_is_help=True,
)
gcp_app = typer.Typer(
    help="Manage Floci GCP-compatible local endpoints (port 4588).",
    no_args_is_help=True,
)
azure_app = typer.Typer(
    help="Manage Floci Azure-compatible local endpoints (port 4577).",
    no_args_is_help=True,
)
ai_app = typer.Typer(
    help="RAIOS Intelligence: local LLM & embedding runtime (Docker Model Runner / Ollama).",
    no_args_is_help=True,
)
function_app = typer.Typer(
    help="Deploy and invoke Lambda-compatible functions through Floci.",
    no_args_is_help=True,
)
compute_app = typer.Typer(
    help="Inspect unified RAIOS compute inventory across Kubernetes.",
    no_args_is_help=True,
)
workload_vis_app = typer.Typer(
    help="Inspect pod readiness, placement, restarts, and Kubernetes events.",
    no_args_is_help=True,
)

app.add_typer(region_app, name="region")
app.add_typer(node_app, name="node")
app.add_typer(compute_app, name="compute")
app.add_typer(workload_vis_app, name="workload")
app.add_typer(workload_app, name="app")
app.add_typer(job_app, name="job")
app.add_typer(function_app, name="function")
app.add_typer(db_app, name="db")
app.add_typer(lakehouse_app, name="lakehouse")
app.add_typer(docdb_app, name="docdb")
app.add_typer(queue_app, name="queue")
app.add_typer(volume_app, name="volume")
app.add_typer(snapshot_app, name="snapshot")
app.add_typer(metrics_app, name="metrics")
app.add_typer(ingress_app, name="ingress")
app.add_typer(ztrust_app, name="ztrust")
app.add_typer(sg_app, name="sg")
app.add_typer(iam_app, name="iam")
app.add_typer(fiber_app, name="fiber")
app.add_typer(autoscale_app, name="autoscale")
app.add_typer(registry_app, name="registry")
app.add_typer(storage_app, name="storage")
app.add_typer(ai_app, name="ai")
app.add_typer(aws_app, name="aws")
app.add_typer(gcp_app, name="gcp")
app.add_typer(azure_app, name="azure")


# --------------------------------------------------
# Storage (Legacy Multi-Cloud)
# --------------------------------------------------


@app.command()
def storageo(
    action: str,
    name: str,
    sync: str = "",
) -> None:
    """Object storage operations across cloud providers."""
    handle_storageo(action, name, sync)


@app.command()
def storageb(
    action: str,
    name: str,
    size: str = "20GB",
    sync: str = "",
) -> None:
    """Block storage operations across cloud providers."""
    handle_storageb(action, name, size, sync)


# --------------------------------------------------
# Doctor
# --------------------------------------------------


@app.command()
def version() -> None:
    """Print the installed RAIOS CLI version."""
    try:
        ver = pkg_version("raioscli")
    except PackageNotFoundError:
        ver = "0.2.0-dev"
    print(f"raioscli {ver}")


@app.command()
def doctor() -> None:
    """Verify Docker Desktop, Docker VMM, kubectl, StorageClass, and Kubernetes readiness."""
    run_doctor()


@app.command()
def logs(
    name: str = typer.Argument(..., help="Workload name (e.g. synthetic-bank, bank, transactions, raios-floci, raios-ai)"),
    tail: int = typer.Option(100, "--tail", help="Number of recent log lines to display."),
) -> None:
    """Fetch recent logs for any RAIOS-managed workload across namespaces."""
    unified_logs(name, tail=tail)


@app.command()
def diagnose(
    name: str = typer.Argument(..., help="Workload name to diagnose (e.g. synthetic-bank, bank, raios-floci)"),
    ai: bool = typer.Option(True, "--ai/--no-ai", help="Include local RAIOS Intelligence summary when available."),
    model: Optional[str] = typer.Option(None, "--model", help="Override local Ollama model (default: smollm2:135m)."),
) -> None:
    """Run deterministic Kubernetes health analysis + grounded local AI triage."""
    diagnose_workload(name, use_ai=ai, model=model)


@app.command()
def console(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host for the Control Plane & Console."),
    port: int = typer.Option(8080, "--port", help="Bind port for the Control Plane & Console."),
) -> None:
    """Launch the RAIOS FastAPI Control Plane and local web Console (/console)."""
    try:
        import uvicorn
    except ImportError:
        print("[RAIOS] Control plane dependencies not installed. Run: pip install -e '.[controlplane]'")
        raise typer.Exit(code=1)

    print(f"[RAIOS] Starting Control Plane API : http://{host}:{port}/docs")
    print(f"[RAIOS] Starting RAIOS Console UI  : http://{host}:{port}/console")
    uvicorn.run("raioscli.controlplane.app:app", host=host, port=port, reload=False)


# --------------------------------------------------
# Region (Phase 1)
# --------------------------------------------------


@region_app.command("init")
def region_init_cmd(
    name: Optional[str] = typer.Option(
        None,
        "--name",
        help="Optional region name (e.g. ap-sg-1, us-west-1). Defaults to ap-sg-1.",
    ),
) -> None:
    """Create (or rename) a local region.yaml definition without deploying."""
    init_region(name=name)


@region_app.command("show")
def region_show_cmd() -> None:
    """Show the configured region settings."""
    show_region()


@region_app.command("status")
def region_status_cmd() -> None:
    """Report context, Kubernetes version, node readiness, storage, and workloads."""
    region_status()


@region_app.command("deploy")
def region_deploy_cmd(
    with_ai: bool = typer.Option(
        True,
        "--with-ai/--no-ai",
        help="Automatically enable Docker Model Runner + ai/smollm2 (0 K8s pod RAM; graceful fallback).",
    ),
    ai_model: str = typer.Option(
        DEFAULT_DIAGNOSE_MODEL,
        "--ai-model",
        help="Tiny local model to pre-pull for RAIOS Intelligence.",
    ),
    with_aws: bool = typer.Option(
        True,
        "--with-aws/--no-aws",
        help="Automatically enable Floci AWS compatibility (needed for Lambda functions & Secrets Manager).",
    ),
    with_multicloud: bool = typer.Option(
        False,
        "--with-multicloud",
        help="Also enable GCP (floci-gcp) and Azure (floci-az) local emulators.",
    ),
    with_metrics: bool = typer.Option(
        True,
        "--with-metrics/--no-metrics",
        help="Automatically deploy lightweight metrics-server (~30 MiB RAM) for CPU/RAM metrics.",
    ),
    with_console: bool = typer.Option(
        True,
        "--with-console/--no-console",
        help="Automatically start the RAIOS Web Console & Control Plane in the background.",
    ),
    console_port: int = typer.Option(
        8080,
        "--console-port",
        help="Port for the background RAIOS Web Console.",
    ),
) -> None:
    """Validate Kubernetes, bootstrap RAIOS namespaces, Floci AWS, AI, Metrics, and Web Console."""
    deploy_region(
        with_ai=with_ai,
        ai_model=ai_model,
        with_aws=with_aws,
        with_multicloud=with_multicloud,
        with_metrics=with_metrics,
        with_console=with_console,
        console_port=console_port,
    )


@region_app.command("destroy")
def region_destroy_cmd(
    delete_data: bool = typer.Option(
        False,
        "--delete-data",
        help="Also delete RAIOS namespaces and persistent volume claims (PVCs).",
    ),
) -> None:
    """Remove RAIOS-managed platform resources (preserves PVCs by default)."""
    region_destroy(delete_data=delete_data)


@region_app.command("stop")
def region_stop_cmd() -> None:
    """Hibernate the RAIOS region (scales workloads to 0 while preserving all PVCs)."""
    region_stop()


@region_app.command("start")
def region_start_cmd(
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait until restored workloads become ready.",
    ),
    timeout: str = typer.Option("180s", "--timeout", help="Rollout wait timeout per workload."),
    with_console: bool = typer.Option(
        True,
        "--with-console/--no-console",
        help="Restart the background RAIOS Web Console.",
    ),
    console_port: int = typer.Option(
        8080,
        "--console-port",
        help="Port for the background RAIOS Web Console.",
    ),
    all_workloads: bool = typer.Option(
        False,
        "--all",
        help="Also start any 0-replica workloads that were stopped individually before 'region stop'.",
    ),
) -> None:
    """Resume a stopped RAIOS region and reattach all persistent PVCs."""
    region_start(
        wait=wait,
        timeout=timeout,
        with_console=with_console,
        console_port=console_port,
        all_workloads=all_workloads,
    )


@region_app.command("restart")
def region_restart_cmd(
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait until restarted workloads become ready.",
    ),
    timeout: str = typer.Option("180s", "--timeout", help="Rollout wait timeout per workload."),
    with_console: bool = typer.Option(
        True,
        "--with-console/--no-console",
        help="Restart the background RAIOS Web Console.",
    ),
    console_port: int = typer.Option(
        8080,
        "--console-port",
        help="Port for the background RAIOS Web Console.",
    ),
) -> None:
    """Restart all RAIOS-managed workloads while preserving all persistent PVCs."""
    region_restart(
        wait=wait,
        timeout=timeout,
        with_console=with_console,
        console_port=console_port,
    )


# --------------------------------------------------
# Node
# --------------------------------------------------


@node_app.command("list")
def node_list_cmd() -> None:
    """List Kubernetes nodes."""
    node_list()


@node_app.command("show")
def node_show_cmd(
    name: str = typer.Argument(..., help="Kubernetes node name"),
) -> None:
    """Describe a Kubernetes node."""
    node_show(name)


@node_app.command("status")
def node_status_cmd(
    name: Optional[str] = typer.Argument(None, help="Optional node name"),
) -> None:
    """Show status for a node (or all nodes)."""
    node_status(name)


@node_app.command("workloads")
def node_workloads_cmd(
    name: str = typer.Argument(..., help="Kubernetes node name (e.g. docker-desktop)"),
) -> None:
    """List RAIOS-managed pods scheduled on a Kubernetes node."""
    node_workloads(name)


# --------------------------------------------------
# Compute & Workload Visibility (Phase 4)
# --------------------------------------------------


@compute_app.command("list")
def compute_list_cmd() -> None:
    """List all RAIOS-managed workloads across namespaces."""
    compute_list()


@compute_app.command("create")
def compute_create_cmd(
    name: str = typer.Argument(..., help="Instance name (e.g. devbox)"),
    os_name: str = typer.Option("ubuntu", "--os", help="OS preset (ubuntu, amazonlinux, alpine, debian) or custom image."),
    size: str = typer.Option("small", "--size", help="Instance size profile: small, medium, or large."),
    disk: str = typer.Option("2Gi", "--disk", help="Persistent /workspace PVC disk size (e.g. 2Gi, 10Gi)."),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for instance to become ready."),
) -> None:
    """Create a VM-style Linux compute instance with a persistent /workspace disk."""
    compute_create(name, os_name=os_name, size=size, disk=disk, wait=wait)


@compute_app.command("start")
def compute_start_cmd(
    name: str = typer.Argument(..., help="Instance name (e.g. devbox)"),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for instance to start."),
) -> None:
    """Start a stopped compute instance."""
    compute_start(name, wait=wait)


@compute_app.command("stop")
def compute_stop_cmd(
    name: str = typer.Argument(..., help="Instance name (e.g. devbox)"),
) -> None:
    """Stop a compute instance (preserves /workspace disk PVC)."""
    compute_stop(name)


@compute_app.command("ssh")
def compute_ssh_cmd(
    name: str = typer.Argument(..., help="Instance name (e.g. devbox)"),
    root: bool = typer.Option(
        False,
        "--root",
        help="Connect as root (break-glass admin). Defaults to non-root 'raios-user'.",
    ),
) -> None:
    """Open an interactive shell inside a compute instance (defaults to raios-user)."""
    compute_ssh(name, as_root=root)


@compute_app.command("delete")
def compute_delete_cmd(
    name: str = typer.Argument(..., help="Instance name (e.g. devbox)"),
    delete_data: bool = typer.Option(False, "--delete-data", help="Also delete the persistent /workspace disk PVC."),
) -> None:
    """Delete a compute instance (preserves /workspace disk by default)."""
    compute_delete(name, delete_data=delete_data)


@workload_vis_app.command("show")
def workload_show_cmd(
    name: str = typer.Argument(..., help="Workload name (e.g. synthetic-bank, bank, hello)"),
) -> None:
    """Show pod readiness, placement, restarts, resources, and failure reasons."""
    workload_show(name)


@workload_vis_app.command("events")
def workload_events_cmd(
    name: str = typer.Argument(..., help="Workload name (e.g. synthetic-bank, bank, hello)"),
    limit: int = typer.Option(20, "--limit", help="Maximum number of recent events to display."),
) -> None:
    """Show recent Kubernetes events for a workload."""
    workload_events(name, limit=limit)


# --------------------------------------------------
# App (Phase 3A Workloads)
# --------------------------------------------------


@workload_app.command("deploy")
def app_deploy_cmd(
    name: str = typer.Argument(..., help="Application name (catalog: hello, synthetic-bank; or any name with --image)"),
    image: Optional[str] = typer.Option(None, "--image", help="Container image to deploy (e.g. nginx:alpine, myapp:dev)."),
    port: int = typer.Option(80, "--port", help="Container/Service HTTP port (used with --image)."),
    replicas: int = typer.Option(1, "--replicas", help="Initial replica count (used with --image)."),
    env: Optional[list[str]] = typer.Option(None, "--env", help="Environment variable KEY=VALUE (repeatable, used with --image)."),
    vpc: Optional[str] = typer.Option(
        None,
        "--vpc",
        "--namespace",
        "-n",
        help="Target VPC / namespace (e.g. raios-workloads, raios-dev, staging). Defaults to raios-workloads.",
    ),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait for rollout completion before returning.",
    ),
    timeout: str = typer.Option(
        "120s",
        "--timeout",
        help="Rollout wait timeout (e.g. 120s).",
    ),
) -> None:
    """Deploy a catalog app or any custom container image to Kubernetes."""
    app_deploy(
        name,
        image=image,
        port=port,
        replicas=replicas,
        env=env,
        namespace=vpc,
        wait=wait,
        timeout=timeout,
    )


@workload_app.command("list")
def app_list_cmd() -> None:
    """List deployed RAIOS applications."""
    app_list()


@workload_app.command("status")
def app_status_cmd(
    name: str = typer.Argument(..., help="Application or deployment name"),
) -> None:
    """Check deployment status and service endpoint of an application."""
    app_status(name)


@workload_app.command("logs")
def app_logs_cmd(
    name: str = typer.Argument(..., help="Application or deployment name"),
    tail: int = typer.Option(100, "--tail", help="Number of recent log lines to show."),
) -> None:
    """Show recent logs from an application deployment."""
    app_logs(name, tail=tail)


@workload_app.command("restart")
def app_restart_cmd(
    name: str = typer.Argument(..., help="Application or deployment name"),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait for restart rollout completion.",
    ),
) -> None:
    """Restart an application deployment."""
    app_restart(name, wait=wait)


@workload_app.command("scale")
def app_scale_cmd(
    name: str = typer.Argument(..., help="Application or deployment name"),
    replicas: int = typer.Argument(..., help="Desired replica count"),
) -> None:
    """Scale an application deployment."""
    app_scale(name, replicas)


@workload_app.command("delete")
def app_delete_cmd(
    name: str = typer.Argument(..., help="Application name (e.g. hello)"),
    vpc: Optional[str] = typer.Option(
        None,
        "--vpc",
        "--namespace",
        "-n",
        help="VPC / namespace where the app is deployed (defaults to raios-workloads).",
    ),
) -> None:
    """Delete a deployed RAIOS application."""
    app_delete(name, namespace=vpc)


@workload_app.command("shell")
def app_shell_cmd(
    name: str = typer.Argument(..., help="Application name (e.g. web, synthetic-bank, hello)"),
    cmd: Optional[str] = typer.Option(None, "--cmd", help="Optional shell/command to run."),
    root: bool = typer.Option(
        False,
        "--root",
        help="Connect as root (break-glass admin). Defaults to non-root 'raios-user'.",
    ),
) -> None:
    """Open an interactive shell inside a deployed application container (defaults to raios-user)."""
    app_shell(name, cmd=cmd, as_root=root)


# --------------------------------------------------
# Database (Phase 5A PostgreSQL)
# --------------------------------------------------


@db_app.command("create")
def db_create_cmd(
    name: str = typer.Argument(..., help="Database name (e.g. bank, shop)"),
    engine: str = typer.Option(
        "postgres",
        "--engine",
        "-e",
        help="SQL engine: 'postgres' (PostgreSQL 16) or 'mysql' (MariaDB 11.4).",
    ),
    size: str = typer.Option("1Gi", "--size", help="Persistent volume size (e.g. 1Gi, 5Gi)."),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait for database StatefulSet to become ready.",
    ),
    timeout: str = typer.Option("180s", "--timeout", help="Rollout wait timeout."),
) -> None:
    """Create a persistent PostgreSQL or MySQL/MariaDB database (StatefulSet + Service + Secret + PVC)."""
    db_create(name, engine=engine, size=size, wait=wait, timeout=timeout)


@db_app.command("list")
def db_list_cmd() -> None:
    """List RAIOS-managed PostgreSQL databases."""
    db_list()


@db_app.command("status")
def db_status_cmd(
    name: str = typer.Argument(..., help="Database name (e.g. bank)"),
) -> None:
    """Show StatefulSet, PVC, and endpoint status for a database."""
    db_status(name)


@db_app.command("insights")
def db_insights_cmd(
    name: str = typer.Argument(..., help="Database name (e.g. bank)"),
) -> None:
    """Show lightweight RDS Performance Insights (cache hit ratio, connections, queries, table scans)."""
    db_insights(name)


@db_app.command("credentials")
def db_credentials_cmd(
    name: str = typer.Argument(..., help="Database name (e.g. bank)"),
) -> None:
    """Display generated connection credentials and DATABASE_URL."""
    db_credentials(name)


@db_app.command("connect")
def db_connect_cmd(
    name: str = typer.Argument(..., help="Database name (e.g. bank)"),
) -> None:
    """Open an interactive psql session inside the database pod."""
    db_connect(name)


@db_app.command("logs")
def db_logs_cmd(
    name: str = typer.Argument(..., help="Database name (e.g. bank)"),
    tail: int = typer.Option(100, "--tail", help="Number of recent log lines to show."),
) -> None:
    """Show recent PostgreSQL logs."""
    db_logs(name, tail=tail)


@db_app.command("restart")
def db_restart_cmd(
    name: str = typer.Argument(..., help="Database name (e.g. bank)"),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait for restart rollout completion.",
    ),
) -> None:
    """Restart a PostgreSQL StatefulSet (data persists on PVC)."""
    db_restart(name, wait=wait)


@db_app.command("delete")
def db_delete_cmd(
    name: str = typer.Argument(..., help="Database name (e.g. bank)"),
    delete_data: bool = typer.Option(
        False,
        "--delete-data",
        help="Also delete the PVC and credentials Secret (destructive).",
    ),
) -> None:
    """Delete a PostgreSQL database (preserves PVC by default)."""
    db_delete(name, delete_data=delete_data)


# --------------------------------------------------
# Queue (Phase 5B Redis)
# --------------------------------------------------


@queue_app.command("create")
def queue_create_cmd(
    name: str = typer.Argument(..., help="Queue name (e.g. transactions)"),
    persist: bool = typer.Option(
        True,
        "--persist/--no-persist",
        help="Enable PVC-backed AOF persistence (default: enabled).",
    ),
    size: str = typer.Option("512Mi", "--size", help="Persistent volume size when --persist is enabled."),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait for Redis StatefulSet to become ready.",
    ),
    timeout: str = typer.Option("120s", "--timeout", help="Rollout wait timeout."),
) -> None:
    """Create a Redis-backed message queue (StatefulSet + Service + Secret + optional PVC)."""
    queue_create(name, persist=persist, size=size, wait=wait, timeout=timeout)


@queue_app.command("list")
def queue_list_cmd() -> None:
    """List RAIOS-managed Redis queues."""
    queue_list()


@queue_app.command("status")
def queue_status_cmd(
    name: str = typer.Argument(..., help="Queue name (e.g. transactions)"),
) -> None:
    """Show StatefulSet, queue depth, storage, and endpoint status."""
    queue_status(name)


@queue_app.command("credentials")
def queue_credentials_cmd(
    name: str = typer.Argument(..., help="Queue name (e.g. transactions)"),
) -> None:
    """Display generated Redis connection credentials and REDIS_URL."""
    queue_credentials(name)


@queue_app.command("send")
def queue_send_cmd(
    name: str = typer.Argument(..., help="Queue name (e.g. transactions)"),
    message: str = typer.Argument(..., help="Message string or path to a file (e.g. message.json)"),
) -> None:
    """Enqueue a message (literal string or file contents) into the queue."""
    queue_send(name, message)


@queue_app.command("receive")
def queue_receive_cmd(
    name: str = typer.Argument(..., help="Queue name (e.g. transactions)"),
) -> None:
    """Dequeue and print the next FIFO message from the queue."""
    queue_receive(name)


@queue_app.command("logs")
def queue_logs_cmd(
    name: str = typer.Argument(..., help="Queue name (e.g. transactions)"),
    tail: int = typer.Option(100, "--tail", help="Number of recent log lines to show."),
) -> None:
    """Show recent Redis queue logs."""
    queue_logs(name, tail=tail)


@queue_app.command("restart")
def queue_restart_cmd(
    name: str = typer.Argument(..., help="Queue name (e.g. transactions)"),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait for restart rollout completion.",
    ),
) -> None:
    """Restart a Redis queue StatefulSet."""
    queue_restart(name, wait=wait)


@queue_app.command("delete")
def queue_delete_cmd(
    name: str = typer.Argument(..., help="Queue name (e.g. transactions)"),
    delete_data: bool = typer.Option(
        False,
        "--delete-data",
        help="Also delete the PVC and credentials Secret (destructive).",
    ),
) -> None:
    """Delete a Redis queue (preserves PVC by default)."""
    queue_delete(name, delete_data=delete_data)


# --------------------------------------------------
# Document Databases (FerretDB v2 — MongoDB-Compatible)
# --------------------------------------------------


@docdb_app.command("create")
def docdb_create_cmd(
    name: str = typer.Argument(..., help="Document DB name (e.g. catalog)"),
    size: str = typer.Option("1Gi", "--size", help="Persistent volume size (e.g. 1Gi, 5Gi)."),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait until FerretDB and its PostgreSQL DocumentDB backend are ready.",
    ),
    timeout: int = typer.Option(240, "--timeout", help="Rollout wait timeout in seconds."),
) -> None:
    """Create a persistent MongoDB-compatible FerretDB v2 document database."""
    docdb_create(name, size=size, wait=wait, timeout=timeout)


@docdb_app.command("list")
def docdb_list_cmd() -> None:
    """List RAIOS-managed FerretDB document databases."""
    docdb_list()


@docdb_app.command("status")
def docdb_status_cmd(
    name: str = typer.Argument(..., help="Document DB name (e.g. catalog)"),
) -> None:
    """Show StatefulSet, Service, and PVC status for a FerretDB database."""
    docdb_status(name)


@docdb_app.command("insights")
def docdb_insights_cmd(
    name: str = typer.Argument(..., help="Document DB name (e.g. catalog, ploan)"),
) -> None:
    """Show lightweight DocumentDB / FerretDB Performance Insights (0 MiB extra RAM)."""
    docdb_insights(name)


@docdb_app.command("credentials")
def docdb_credentials_cmd(
    name: str = typer.Argument(..., help="Document DB name (e.g. catalog)"),
    as_json: bool = typer.Option(False, "--json", help="Print credentials as JSON."),
) -> None:
    """Show MongoDB URI and credentials for a FerretDB database."""
    docdb_credentials(name, as_json=as_json)


@docdb_app.command("connect")
def docdb_connect_cmd(
    name: str = typer.Argument(..., help="Document DB name (e.g. catalog)"),
    sql: bool = typer.Option(
        False,
        "--sql",
        help="Connect to the underlying PostgreSQL DocumentDB container via psql.",
    ),
) -> None:
    """Open an interactive mongosh (or --sql psql) session to a FerretDB database."""
    docdb_connect(name, sql=sql)


@docdb_app.command("logs")
def docdb_logs_cmd(
    name: str = typer.Argument(..., help="Document DB name (e.g. catalog)"),
    tail: int = typer.Option(100, "--tail", help="Number of log lines to display."),
    container: str = typer.Option(
        "ferretdb",
        "--container",
        help="Container logs to inspect ('ferretdb' or 'postgres').",
    ),
) -> None:
    """Show logs for a FerretDB document database."""
    docdb_logs(name, tail=tail, container=container)


@docdb_app.command("restart")
def docdb_restart_cmd(
    name: str = typer.Argument(..., help="Document DB name (e.g. catalog)"),
) -> None:
    """Restart a FerretDB document database StatefulSet."""
    docdb_restart(name)


@docdb_app.command("delete")
def docdb_delete_cmd(
    name: str = typer.Argument(..., help="Document DB name (e.g. catalog)"),
    delete_data: bool = typer.Option(
        False,
        "--delete-data",
        help="Also delete the persistent volume claim (destructive).",
    ),
) -> None:
    """Delete a FerretDB document database (preserves PVC by default)."""
    docdb_delete(name, delete_data=delete_data)


# --------------------------------------------------
# Volumes (Phase 5C PVCs)
# --------------------------------------------------


@volume_app.command("create")
def volume_create_cmd(
    name: str = typer.Argument(..., help="Volume name (e.g. bank-data)"),
    size: str = typer.Option("1Gi", "--size", help="Volume capacity (e.g. 1Gi, 5Gi)."),
) -> None:
    """Create a persistent volume (PVC)."""
    volume_create(name, size=size)


@volume_app.command("list")
def volume_list_cmd() -> None:
    """List RAIOS-managed volumes."""
    volume_list()


@volume_app.command("status")
def volume_status_cmd(
    name: str = typer.Argument(..., help="Volume name (e.g. bank-data)"),
) -> None:
    """Show PVC status for a volume."""
    volume_status(name)


@volume_app.command("delete")
def volume_delete_cmd(
    name: str = typer.Argument(..., help="Volume name (e.g. bank-data)"),
) -> None:
    """Delete a persistent volume (PVC)."""
    volume_delete(name)


# --------------------------------------------------
# Snapshots & Portable Backups
# --------------------------------------------------


@snapshot_app.command("create")
def snapshot_create_cmd(
    name: Optional[str] = typer.Argument(
        None,
        help="Optional snapshot name (e.g. pre-migration). Auto-timestamped if omitted.",
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Replace an existing snapshot with the same name.",
    ),
) -> None:
    """Create a point-in-time snapshot of PostgreSQL, FerretDB, Redis, and Floci state."""
    snapshot_create(name, overwrite=overwrite)


@snapshot_app.command("list")
def snapshot_list_cmd() -> None:
    """List saved local snapshots and backups."""
    snapshot_list()


@snapshot_app.command("show")
def snapshot_show_cmd(
    name: str = typer.Argument(..., help="Snapshot name to inspect (e.g. pre-migration)"),
    as_json: bool = typer.Option(False, "--json", help="Output snapshot manifest as JSON."),
) -> None:
    """Show captured artifacts, sizes, and SHA-256 checksums for a snapshot."""
    snapshot_show(name, as_json=as_json)


@snapshot_app.command("restore")
def snapshot_restore_cmd(
    name: str = typer.Argument(..., help="Snapshot name to restore (e.g. pre-migration)"),
) -> None:
    """Verify SHA-256 checksums and restore a snapshot into the active region."""
    snapshot_restore(name)


@snapshot_app.command("export")
def snapshot_export_cmd(
    name: str = typer.Argument(..., help="Snapshot name to export (e.g. pre-migration)"),
    out: Optional[str] = typer.Option(
        None,
        "--out",
        "-o",
        help="Output .tar.gz path (defaults to <name>.tar.gz).",
    ),
) -> None:
    """Package a snapshot into a single portable .tar.gz backup archive."""
    snapshot_export(name, out_path=out)


@snapshot_app.command("import")
def snapshot_import_cmd(
    archive: str = typer.Argument(..., help="Path to a .tar.gz RAIOS backup archive"),
    name: Optional[str] = typer.Option(
        None,
        "--name",
        help="Override snapshot name (defaults to archive filename).",
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Replace an existing snapshot with the same name.",
    ),
) -> None:
    """Import and verify a portable .tar.gz backup archive."""
    snapshot_import(archive, name=name, overwrite=overwrite)


@snapshot_app.command("delete")
def snapshot_delete_cmd(
    name: str = typer.Argument(..., help="Snapshot name to delete"),
) -> None:
    """Delete a saved local snapshot."""
    snapshot_delete(name)


# --------------------------------------------------
# Ultra-Thin Metrics (metrics-server)
# --------------------------------------------------


@metrics_app.command("enable")
def metrics_enable_cmd(
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for metrics-server to become ready."),
    timeout: str = typer.Option("120s", "--timeout", help="Rollout wait timeout."),
) -> None:
    """Deploy lightweight Kubernetes metrics-server (~30 MiB RAM)."""
    metrics_enable(wait=wait, timeout=timeout)


@metrics_app.command("status")
def metrics_status_cmd() -> None:
    """Show metrics-server readiness and aggregate RAIOS CPU/RAM footprint."""
    metrics_status()


@metrics_app.command("show")
def metrics_show_cmd() -> None:
    """Show live node and per-pod CPU & memory utilization."""
    metrics_show()


@metrics_app.command("disable")
def metrics_disable_cmd() -> None:
    """Remove metrics-server from kube-system."""
    metrics_disable()


# --------------------------------------------------
# Local Ingress & DNS (Caddy ~24 MiB)
# --------------------------------------------------


@ingress_app.command("enable")
def ingress_enable_cmd(
    port: int = typer.Option(
        INGRESS_DEFAULT_PORT,
        "--port",
        help="Host LoadBalancer port for Local Ingress (default: 8090).",
    ),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for Caddy ingress to become ready."),
    timeout: str = typer.Option("120s", "--timeout", help="Rollout wait timeout."),
) -> None:
    """Deploy ultra-thin Caddy Local Ingress & DNS (~24 MiB RAM)."""
    ingress_enable(port=port, wait=wait, timeout=timeout)


@ingress_app.command("expose")
def ingress_expose_cmd(
    name: str = typer.Argument(..., help="Route name (e.g. synthetic-bank -> http://synthetic-bank.localhost:8090)"),
    port: int = typer.Option(8000, "--port", help="Target Kubernetes Service port."),
    service: Optional[str] = typer.Option(None, "--service", help="Target Kubernetes Service name (defaults to route name)."),
    namespace: Optional[str] = typer.Option(None, "--namespace", help="Target namespace (defaults to raios-workloads)."),
    peers: Optional[str] = typer.Option(None, "--peers", help="Comma-separated Fiber peer regions for Global LB (e.g. us-west-1)."),
    policy: str = typer.Option("failover", "--policy", help="Global LB policy: failover (active-passive) or round_robin."),
    health_path: str = typer.Option("/health", "--health-path", help="Health check path for multi-region failover."),
) -> None:
    """Expose a Kubernetes Service on a clean local URL (optionally with multi-region Global LB)."""
    peer_list = [p.strip() for p in peers.split(",") if p.strip()] if peers else None
    ingress_expose(
        name,
        service=service,
        port=port,
        namespace=namespace,
        peers=peer_list,
        policy=policy,
        health_path=health_path,
    )


@ingress_app.command("list")
def ingress_list_cmd() -> None:
    """List exposed Local Ingress routes and URLs."""
    ingress_list()


@ingress_app.command("delete")
def ingress_delete_cmd(
    name: str = typer.Argument(..., help="Route name to remove"),
) -> None:
    """Remove an exposed Local Ingress route."""
    ingress_delete(name)


@ingress_app.command("disable")
def ingress_disable_cmd() -> None:
    """Remove Caddy Local Ingress from raios-system."""
    ingress_disable()


# --------------------------------------------------
# RAIOS ZTrust & Landing Zone (Zero-Trust IAM + dev/prod)
# --------------------------------------------------


@lz_app.command("deploy")
def lz_deploy_cmd() -> None:
    """Deploy isolated raios-dev & raios-prod Landing Zone (PSS, NetworkPolicies, Quotas, RBAC)."""
    landing_zone_deploy()


@lz_app.command("status")
def lz_status_cmd() -> None:
    """Show Landing Zone environment status and guardrails."""
    data = landing_zone_status()
    print("\nRAIOS ZTRUST LANDING ZONE STATUS")
    print("----------------------------------------------------------------------------")
    print(f"{'Env':<8}{'Namespace':<14}{'State':<12}{'PSS':<12}{'NetPol':<9}{'Quotas':<9}{'Roles'}")
    print("----------------------------------------------------------------------------")
    for e in data["environments"]:
        st = "Active" if e["deployed"] else "Not Deployed"
        print(
            f"{e['env']:<8}{e['namespace']:<14}{st:<12}{e['pss_enforce']:<12}"
            f"{e['network_policies']:<9}{e['quotas']:<9}{e['rbac_roles']}"
        )
    print("")


@lz_app.command("destroy")
def lz_destroy_cmd() -> None:
    """Remove raios-dev and raios-prod Landing Zone namespaces."""
    landing_zone_destroy()


@lz_app.command("create")
def lz_create_cmd(
    name: str = typer.Argument(..., help="Custom VPC / Landing Zone name (e.g. staging, uat, payments)"),
    pss: str = typer.Option("restricted", "--pss", help="Pod Security Standard: restricted or baseline."),
    cpu: str = typer.Option("2", "--cpu", help="CPU ResourceQuota limit (e.g. 2, 4)."),
    mem: str = typer.Option("2Gi", "--mem", help="Memory ResourceQuota limit (e.g. 2Gi, 4Gi)."),
) -> None:
    """Create a custom isolated VPC / Landing Zone namespace (raios-<name>, 0 MiB RAM)."""
    vpc_create(name, pss_enforce=pss, cpu_limit=cpu, mem_limit=mem)


@lz_app.command("delete")
def lz_delete_cmd(
    name: str = typer.Argument(..., help="Custom VPC / Landing Zone name to delete (e.g. staging or raios-staging)"),
) -> None:
    """Delete a custom VPC / Landing Zone namespace."""
    vpc_delete(name)


@ztrust_app.command("check")
def ztrust_check_cmd(
    principal: str = typer.Argument(..., help="Principal (dev-deployer, prod-deployer, viewer, workload, admin)"),
    action: str = typer.Argument(..., help="Action (read, deploy, snapshot, delete, exec)"),
    env: str = typer.Argument(..., help="Target environment (dev, prod, workloads, system)"),
) -> None:
    """Evaluate a Zero-Trust policy decision (ALLOW / DENY)."""
    ztrust_check(principal, action, env)


@ztrust_app.command("audit")
def ztrust_audit_cmd() -> None:
    """Run a live Zero-Trust security posture audit (0-100 score)."""
    ztrust_audit()


# --------------------------------------------------
# VPC & Security Groups (Kubernetes NetworkPolicies)
# --------------------------------------------------


@sg_app.command("list")
def sg_list_cmd() -> None:
    """List RAIOS VPC environments and Security Group rules."""
    sg_list()


@sg_app.command("allow")
def sg_allow_cmd(
    source: str = typer.Argument(..., help="Source workload label (e.g. synthetic-bank)"),
    target: str = typer.Argument(..., help="Target workload label (e.g. raios-db-bank)"),
    port: int = typer.Option(..., "--port", help="Allowed TCP/UDP port (e.g. 5432, 6379, 8000)."),
    namespace: str = typer.Option("raios-workloads", "--namespace", "-n", help="Target VPC / namespace."),
    protocol: str = typer.Option("TCP", "--protocol", help="Protocol (TCP or UDP)."),
) -> None:
    """Create an inbound Security Group allow rule between two workloads."""
    sg_allow(source, target, port=port, namespace=namespace, protocol=protocol)


@sg_app.command("delete")
def sg_delete_cmd(
    name: str = typer.Argument(..., help="Security Group rule name (e.g. raios-sg-app-to-db-5432)"),
    namespace: str = typer.Option("raios-workloads", "--namespace", "-n", help="VPC / namespace."),
) -> None:
    """Delete a Security Group NetworkPolicy rule."""
    sg_delete(name, namespace=namespace)


@sg_app.command("vpc-create")
def sg_vpc_create_cmd(
    name: str = typer.Argument(..., help="Custom VPC name (e.g. staging, payments)"),
    pss: str = typer.Option("restricted", "--pss", help="Pod Security Standard: restricted or baseline."),
    cpu: str = typer.Option("2", "--cpu", help="CPU ResourceQuota limit (e.g. 2, 4)."),
    mem: str = typer.Option("2Gi", "--mem", help="Memory ResourceQuota limit (e.g. 2Gi, 4Gi)."),
) -> None:
    """Create an isolated custom VPC namespace with default-deny Security Groups (0 MiB RAM)."""
    vpc_create(name, pss_enforce=pss, cpu_limit=cpu, mem_limit=mem)


@sg_app.command("vpc-delete")
def sg_vpc_delete_cmd(
    name: str = typer.Argument(..., help="VPC name to delete (e.g. staging or raios-staging)"),
) -> None:
    """Delete a custom VPC namespace."""
    vpc_delete(name)


# --------------------------------------------------
# RAIOS IAM Users & Role Assignment
# --------------------------------------------------


@iam_user_app.command("create")
def iam_user_create_cmd(
    username: str = typer.Argument(..., help="IAM username (e.g. alice)"),
    role: str = typer.Option("viewer", "--role", help="Scoped role: viewer, deployer, or admin."),
    env: str = typer.Option("dev", "--env", help="Target environment: dev, prod, or workloads."),
) -> None:
    """Create a RAIOS IAM user with a least-privilege Kubernetes ServiceAccount & RBAC RoleBinding."""
    iam_user_create(username, role=role, env=env)


@iam_user_app.command("list")
def iam_user_list_cmd() -> None:
    """List RAIOS IAM users and their scoped environment roles."""
    iam_user_list()


@iam_user_app.command("delete")
def iam_user_delete_cmd(
    username: str = typer.Argument(..., help="IAM username to delete"),
) -> None:
    """Delete a RAIOS IAM user and revoke all Kubernetes RBAC bindings."""
    iam_user_delete(username)


@iam_role_app.command("assign")
def iam_role_assign_cmd(
    username: str = typer.Argument(..., help="IAM username (e.g. alice)"),
    role: str = typer.Option(..., "--role", help="Role to assign (built-in or custom)."),
    env: str = typer.Option(..., "--env", help="Target environment: dev, prod, or workloads."),
) -> None:
    """Assign a scoped RBAC role in an environment to an IAM user."""
    iam_role_assign(username, role=role, env=env)


@iam_role_app.command("create")
def iam_role_create_cmd(
    name: str = typer.Argument(..., help="Custom role name (e.g. auditor, db-ops)"),
    actions: str = typer.Option(
        "read,snapshot",
        "--actions",
        help="Comma-separated permitted actions: read, deploy, snapshot, delete, exec.",
    ),
) -> None:
    """Create a custom least-privilege IAM role."""
    iam_role_create(name, actions=[a.strip() for a in actions.split(",") if a.strip()])


@iam_role_app.command("list")
def iam_role_list_cmd() -> None:
    """List built-in and custom RAIOS IAM roles."""
    iam_role_list()


@iam_role_app.command("delete")
def iam_role_delete_cmd(
    name: str = typer.Argument(..., help="Custom role name to delete"),
) -> None:
    """Delete a custom RAIOS IAM role."""
    iam_role_delete(name)


# --------------------------------------------------
# RAIOS Fiber (Multi-Laptop Federation & Failover)
# --------------------------------------------------


@fiber_app.command("init")
def fiber_init_cmd(
    port: int = typer.Option(8080, "--port", help="Control Plane port exposed over mesh."),
    rotate: bool = typer.Option(False, "--rotate", help="Rotate the local Zero-Trust Fiber bearer token."),
) -> None:
    """Initialize RAIOS Fiber identity, mesh IP, and Zero-Trust bearer token."""
    fiber_init(port=port, rotate_token=rotate)


@fiber_app.command("status")
def fiber_status_cmd() -> None:
    """Show local region & live health/latency/arch of all federated peer laptops."""
    fiber_status()


@fiber_peer_app.command("add")
def fiber_peer_add_cmd(
    region: str = typer.Argument(..., help="Remote region name (e.g. us-west-1)"),
    url: str = typer.Argument(..., help="Remote Control Plane URL (e.g. http://100.64.0.11:8080)"),
    token: str = typer.Option(..., "--token", help="Zero-Trust Fiber bearer token from the remote laptop."),
) -> None:
    """Register a remote laptop (Mac ARM / Windows / Linux) as a federated RAIOS region."""
    fiber_peer_add(region, url, token=token)


@fiber_peer_app.command("list")
def fiber_peer_list_cmd() -> None:
    """List federated RAIOS Fiber peer regions."""
    fiber_status()


@fiber_peer_app.command("remove")
def fiber_peer_remove_cmd(
    region: str = typer.Argument(..., help="Peer region name to remove"),
) -> None:
    """Remove a federated RAIOS Fiber peer region."""
    fiber_peer_remove(region)


@fiber_app.command("deploy")
def fiber_deploy_cmd(
    app_name: str = typer.Argument(..., help="App name (e.g. synthetic-bank, hello, or custom name)"),
    region: str = typer.Option(..., "--region", help="Target federated peer region (e.g. us-west-1)."),
    image: Optional[str] = typer.Option(None, "--image", help="Optional custom Docker image (use multi-arch buildx for amd64/arm64)."),
    port: int = typer.Option(80, "--port", help="Container port for custom image deployments."),
) -> None:
    """Deploy an application onto a remote federated RAIOS Fiber laptop."""
    fiber_remote_deploy(app_name, region=region, image=image, port=port)


@fiber_app.command("failover")
def fiber_failover_cmd(
    app_name: str = typer.Argument(..., help="Workload to fail over (e.g. synthetic-bank)"),
    to_region: str = typer.Option(..., "--to", help="Target peer region (e.g. us-west-1)."),
    snapshot: Optional[str] = typer.Option(None, "--snapshot", help="Optional custom snapshot ID."),
) -> None:
    """Snapshot locally, stream over RAIOS Fiber, verify SHA-256, and restore on a peer region."""
    fiber_failover(app_name, to_region=to_region, snapshot_name=snapshot)


@fiber_app.command("scale")
def fiber_scale_cmd(
    app_name: str = typer.Argument(..., help="App name to scale across regions (e.g. synthetic-bank)"),
    replicas: int = typer.Option(..., "--replicas", "-r", help="Target replica count per region."),
    regions: Optional[str] = typer.Option(
        None,
        "--regions",
        help="Comma-separated regions (e.g. ap-sg-1,us-west-1). Defaults to local + all peers.",
    ),
) -> None:
    """Horizontally scale an app across local and federated RAIOS Fiber peer laptops."""
    region_list = [r.strip() for r in regions.split(",") if r.strip()] if regions else None
    fiber_scale(app_name, replicas=replicas, regions=region_list)


# --------------------------------------------------
# Auto-Scaling (HPA for Apps & Compute ASGs)
# --------------------------------------------------


@autoscale_app.command("set")
def autoscale_set_cmd(
    name: str = typer.Argument(..., help="App or compute instance name (e.g. synthetic-bank, devbox)"),
    kind: str = typer.Option("app", "--kind", help="Target kind: 'app' (Deployment) or 'compute' (StatefulSet ASG)."),
    min_replicas: int = typer.Option(1, "--min", help="Minimum replicas."),
    max_replicas: int = typer.Option(4, "--max", help="Maximum replicas."),
    cpu: int = typer.Option(60, "--cpu", help="Target average CPU utilization percentage (10-100)."),
) -> None:
    """Enable Kubernetes HorizontalPodAutoscaler for an app or compute instance group."""
    autoscale_set(name, kind=kind, min_replicas=min_replicas, max_replicas=max_replicas, cpu_percent=cpu)


@autoscale_app.command("list")
def autoscale_list_cmd() -> None:
    """List active RAIOS autoscaling policies."""
    autoscale_list()


@autoscale_app.command("delete")
def autoscale_delete_cmd(
    name: str = typer.Argument(..., help="Workload or HPA name to remove"),
) -> None:
    """Remove a RAIOS autoscaling policy."""
    autoscale_delete(name)


# --------------------------------------------------
# Private OCI Container Registry (ECR / GAR / ACR)
# --------------------------------------------------


@registry_app.command("enable")
def registry_enable_cmd(
    port: int = typer.Option(REGISTRY_PORT, "--port", help="Registry LoadBalancer port (default: 5000)."),
    size: str = typer.Option("5Gi", "--size", help="Persistent PVC size for stored OCI images."),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait until registry pod is ready."),
    timeout: str = typer.Option("120s", "--timeout", help="Rollout wait timeout."),
) -> None:
    """Deploy a persistent private OCI Container Registry (~24 MiB RAM)."""
    registry_enable(port=port, size=size, wait=wait, timeout=timeout)


@registry_app.command("list")
def registry_list_cmd() -> None:
    """List repositories and tags stored in the private RAIOS Container Registry."""
    registry_list()


@registry_app.command("status")
def registry_status_cmd() -> None:
    """Show status and catalog of the private RAIOS Container Registry."""
    registry_list()


@registry_app.command("disable")
def registry_disable_cmd(
    delete_data: bool = typer.Option(False, "--delete-data", help="Also delete the image storage PVC."),
) -> None:
    """Disable the private RAIOS Container Registry (preserves image PVC by default)."""
    registry_disable(delete_data=delete_data)


# --------------------------------------------------
# Object Storage (Phase 5C MinIO S3)
# --------------------------------------------------


@storage_app.command("create")
def storage_create_cmd(
    bucket: str = typer.Argument(..., help="Bucket name (e.g. statements)"),
    size: str = typer.Option("5Gi", "--size", help="Object store PVC size on initial bootstrap."),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait for MinIO object store to become ready.",
    ),
    timeout: str = typer.Option("180s", "--timeout", help="Rollout wait timeout."),
) -> None:
    """Ensure MinIO object store is running and create a bucket."""
    storage_create(bucket, size=size, wait=wait, timeout=timeout)


@storage_app.command("list")
def storage_list_cmd() -> None:
    """List buckets in the RAIOS object store."""
    storage_list()


@storage_app.command("status")
def storage_status_cmd(
    bucket: Optional[str] = typer.Argument(None, help="Optional bucket name"),
) -> None:
    """Show object store health, PVC, endpoint, and optional bucket stats."""
    storage_status(bucket)


@storage_app.command("credentials")
def storage_credentials_cmd() -> None:
    """Display S3 endpoint and MinIO access credentials."""
    storage_credentials()


@storage_app.command("endpoint")
def storage_endpoint_cmd(
    bucket: Optional[str] = typer.Argument(None, help="Optional bucket name"),
) -> None:
    """Print the S3-compatible endpoint (and optional bucket URI)."""
    storage_endpoint(bucket)


@storage_app.command("put")
def storage_put_cmd(
    bucket: str = typer.Argument(..., help="Target bucket name"),
    key: str = typer.Argument(..., help="Object key (e.g. 2026/statement.txt)"),
    source: str = typer.Argument(..., help="Local file path or literal text content"),
) -> None:
    """Upload a file or literal text to a bucket."""
    storage_put(bucket, key, source)


@storage_app.command("get")
def storage_get_cmd(
    bucket: str = typer.Argument(..., help="Source bucket name"),
    key: str = typer.Argument(..., help="Object key"),
    out: Optional[str] = typer.Option(None, "--out", help="Write object content to a local file."),
) -> None:
    """Retrieve an object from a bucket."""
    storage_get(bucket, key, out=out)


@storage_app.command("objects")
def storage_objects_cmd(
    bucket: str = typer.Argument(..., help="Bucket name"),
) -> None:
    """List objects in a bucket."""
    storage_objects(bucket)


@storage_app.command("rm")
def storage_rm_cmd(
    bucket: str = typer.Argument(..., help="Bucket name"),
    key: str = typer.Argument(..., help="Object key to delete"),
) -> None:
    """Delete an object from a bucket."""
    storage_rm(bucket, key)


@storage_app.command("delete")
def storage_delete_cmd(
    bucket: str = typer.Argument(..., help="Bucket name"),
    force: bool = typer.Option(False, "--force", help="Force delete non-empty bucket."),
) -> None:
    """Delete a bucket from the object store."""
    storage_delete(bucket, force=force)


# --------------------------------------------------
# Jobs (Phase 3B)
# --------------------------------------------------


@job_app.command("create")
def job_create_cmd(
    name: str = typer.Argument(..., help="Job name (e.g. database-migration)"),
    image: str = typer.Option(DEFAULT_JOB_IMAGE, "--image", help="Container image."),
    cmd: str = typer.Option("echo 'RAIOS job completed'", "--cmd", help="Shell command to execute."),
    backoff_limit: int = typer.Option(3, "--backoff-limit", help="Retry limit on failure."),
) -> None:
    """Create a one-time Kubernetes Job."""
    job_create(name, image=image, command=cmd, backoff_limit=backoff_limit)


@job_app.command("schedule")
def job_schedule_cmd(
    name: str = typer.Argument(..., help="CronJob name (e.g. nightly-report)"),
    cron: str = typer.Option(..., "--cron", help="5-field cron schedule (e.g. '0 1 * * *')."),
    image: str = typer.Option(DEFAULT_JOB_IMAGE, "--image", help="Container image."),
    cmd: str = typer.Option("echo 'RAIOS scheduled job completed'", "--cmd", help="Shell command to execute."),
    backoff_limit: int = typer.Option(3, "--backoff-limit", help="Retry limit on failure."),
) -> None:
    """Create or update a scheduled Kubernetes CronJob."""
    job_schedule(name, cron=cron, image=image, command=cmd, backoff_limit=backoff_limit)


@job_app.command("run")
def job_run_cmd(
    name: str = typer.Argument(..., help="Job or CronJob name"),
    image: str = typer.Option(DEFAULT_JOB_IMAGE, "--image", help="Container image (for ad-hoc runs)."),
    cmd: str = typer.Option("echo 'RAIOS job run completed'", "--cmd", help="Shell command (for ad-hoc runs)."),
) -> None:
    """Trigger a new run of a CronJob or ad-hoc Job."""
    job_run(name, image=image, command=cmd)


@job_app.command("list")
def job_list_cmd() -> None:
    """List RAIOS-managed Jobs and CronJobs."""
    job_list()


@job_app.command("status")
def job_status_cmd(
    name: str = typer.Argument(..., help="Job or CronJob name"),
) -> None:
    """Show status for a Job or CronJob."""
    job_status(name)


@job_app.command("logs")
def job_logs_cmd(
    name: str = typer.Argument(..., help="Job or CronJob name"),
    tail: int = typer.Option(100, "--tail", help="Number of recent log lines to show."),
) -> None:
    """Show logs for pods belonging to a Job."""
    job_logs(name, tail=tail)


@job_app.command("delete")
def job_delete_cmd(
    name: str = typer.Argument(..., help="Job or CronJob name"),
) -> None:
    """Delete a Job and/or CronJob."""
    job_delete(name)


# --------------------------------------------------
# AWS Compatibility (Phase 6 Floci)
# --------------------------------------------------


@aws_app.command("enable")
def aws_enable_cmd(
    image: str = typer.Option(FLOCI_IMAGE, "--image", help="Pinned Floci container image."),
    size: str = typer.Option("1Gi", "--size", help="Persistent PVC size for Floci state."),
    with_docker: bool = typer.Option(
        False,
        "--with-docker",
        help="Mount /var/run/docker.sock into Floci to enable Docker-backed services like aws rds.",
    ),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for Floci deployment readiness."),
    timeout: str = typer.Option("180s", "--timeout", help="Rollout wait timeout."),
) -> None:
    """Install and enable persistent Floci AWS compatibility gateway in raios-system."""
    aws_enable(
        image=image,
        storage_size=size,
        with_docker=with_docker,
        wait=wait,
        timeout=timeout,
    )


@aws_app.command("status")
def aws_status_cmd() -> None:
    """Report Floci deployment health, version, and endpoint."""
    aws_status()


@aws_app.command("endpoint")
def aws_endpoint_cmd() -> None:
    """Print the Floci AWS-compatible gateway endpoint."""
    aws_endpoint()


@aws_app.command("services")
def aws_services_cmd() -> None:
    """Display the supported AWS compatibility matrix."""
    aws_services()


@aws_app.command("disable")
def aws_disable_cmd(
    delete_data: bool = typer.Option(
        False,
        "--delete-data",
        help="Also delete the persistent Floci PVC (raios-floci-data).",
    ),
) -> None:
    """Disable and remove Floci from raios-system (preserves PVC by default)."""
    aws_disable(delete_data=delete_data)


@aws_app.command("gateway")
def aws_gateway_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host for the RAIOS AWS Gateway."),
    port: int = typer.Option(4566, "--port", help="Bind port for AWS CLI/SDK traffic."),
    floci_url: Optional[str] = typer.Option(
        None,
        "--floci-url",
        help="Explicit upstream Floci URL (disables automatic port-forward when set).",
    ),
    floci_port: int = typer.Option(
        4567,
        "--floci-port",
        help="Local port used for automatic Floci port-forwarding.",
    ),
    auto_forward: bool = typer.Option(
        True,
        "--auto-forward/--no-auto-forward",
        help="Automatically port-forward svc/raios-floci in the background.",
    ),
) -> None:
    """Run the RAIOS AWS Protocol Gateway (RDS -> RAIOS RuntimeProvider, rest -> Floci)."""
    try:
        import uvicorn
    except ImportError:
        print("[RAIOS] Gateway dependencies not installed. Run: pip install -e '.[controlplane]'")
        raise typer.Exit(code=1)

    resolved_floci_url = floci_url or f"http://127.0.0.1:{floci_port}"
    os.environ["RAIOS_FLOCI_URL"] = resolved_floci_url

    pf_proc = None
    if auto_forward and floci_url is None:
        pf_proc = start_floci_port_forward(local_port=floci_port)

    print(f"[RAIOS] AWS Protocol Gateway : http://{host}:{port}")
    print("[RAIOS] Intercepted Services : RDS (Create/Describe/DeleteDBInstance -> RAIOS PostgreSQL)")
    print(f"[RAIOS] Floci Pass-Through   : {resolved_floci_url}")
    try:
        uvicorn.run("raioscli.gateway.aws_gateway:gateway_app", host=host, port=port, reload=False)
    finally:
        stop_floci_port_forward(pf_proc)


# --------------------------------------------------
# Functions (Phase 3C via Floci)
# --------------------------------------------------


@function_app.command("deploy")
def function_deploy_cmd(
    name: str = typer.Argument(..., help="Function name (e.g. process-transfer)"),
    runtime: str = typer.Option(DEFAULT_RUNTIME, "--runtime", help="Lambda runtime."),
    handler: str = typer.Option(DEFAULT_HANDLER, "--handler", help="Handler entry point."),
    code: Optional[str] = typer.Option(None, "--code", help="Path to .py file, .zip, or directory."),
    env: Optional[list[str]] = typer.Option(None, "--env", help="Environment variable (KEY=VALUE), repeatable."),
) -> None:
    """Deploy or update a Lambda-compatible function through Floci."""
    function_deploy(name, runtime=runtime, handler=handler, code_path=code, env=env)


@function_app.command("list")
def function_list_cmd() -> None:
    """List deployed Floci Lambda functions."""
    function_list()


@function_app.command("status")
def function_status_cmd(
    name: str = typer.Argument(..., help="Function name"),
) -> None:
    """Show configuration and status of a function."""
    function_status(name)


@function_app.command("invoke")
def function_invoke_cmd(
    name: str = typer.Argument(..., help="Function name (e.g. process-transfer)"),
    payload: str = typer.Option("{}", "--payload", help="JSON payload string or path to a JSON file."),
) -> None:
    """Invoke a Lambda-compatible function through Floci."""
    function_invoke(name, payload=payload)


@function_app.command("logs")
def function_logs_cmd(
    name: str = typer.Argument(..., help="Function name"),
    tail: int = typer.Option(100, "--tail", help="Number of recent log lines to show."),
) -> None:
    """Show CloudWatch logs for a function."""
    function_logs(name, tail=tail)


@function_app.command("delete")
def function_delete_cmd(
    name: str = typer.Argument(..., help="Function name"),
) -> None:
    """Delete a Lambda-compatible function."""
    function_delete(name)


# --------------------------------------------------
# RAIOS Intelligence (Local AI / Ollama)
# --------------------------------------------------


@ai_app.command("enable")
def ai_enable_cmd(
    backend: str = typer.Option(DEFAULT_AI_BACKEND, "--backend", help="Backend engine: 'dmr' (Docker Model Runner) or 'ollama'."),
    image: str = typer.Option(OLLAMA_IMAGE, "--image", help="Ollama container image (when --backend ollama)."),
    size: str = typer.Option("5Gi", "--size", help="Persistent PVC size (when --backend ollama)."),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for readiness (when --backend ollama)."),
    timeout: str = typer.Option("180s", "--timeout", help="Rollout wait timeout."),
) -> None:
    """Enable RAIOS Intelligence (default: Docker Desktop Model Runner, 0 K8s RAM)."""
    ai_enable(backend=backend, image=image, size=size, wait=wait, timeout=timeout)


@ai_app.command("status")
def ai_status_cmd(
    backend: str = typer.Option(DEFAULT_AI_BACKEND, "--backend", help="Backend engine: 'dmr' or 'ollama'."),
) -> None:
    """Show RAIOS Intelligence status and loaded models."""
    ai_status(backend=backend)


@ai_app.command("endpoint")
def ai_endpoint_cmd(
    backend: str = typer.Option(DEFAULT_AI_BACKEND, "--backend", help="Backend engine: 'dmr' or 'ollama'."),
) -> None:
    """Print the OpenAI-compatible local AI endpoint."""
    ai_endpoint(backend=backend)


@ai_app.command("pull")
def ai_pull_cmd(
    model: str = typer.Argument(..., help="Model tag to pull (e.g. ai/smollm2, ai/qwen2.5)"),
    backend: str = typer.Option(DEFAULT_AI_BACKEND, "--backend", help="Backend engine: 'dmr' or 'ollama'."),
) -> None:
    """Download a local model into RAIOS Intelligence."""
    ai_pull(model, backend=backend)


@ai_app.command("models")
def ai_models_cmd(
    backend: str = typer.Option(DEFAULT_AI_BACKEND, "--backend", help="Backend engine: 'dmr' or 'ollama'."),
) -> None:
    """List cached local models in RAIOS Intelligence."""
    ai_models(backend=backend)


@ai_app.command("chat")
def ai_chat_cmd(
    model: str = typer.Argument(..., help="Model name (e.g. ai/smollm2)"),
    prompt: str = typer.Argument(..., help="Prompt text"),
    backend: str = typer.Option(DEFAULT_AI_BACKEND, "--backend", help="Backend engine: 'dmr' or 'ollama'."),
) -> None:
    """Run a quick local prompt against a RAIOS Intelligence model."""
    ai_chat(model, prompt, backend=backend)


@ai_app.command("disable")
def ai_disable_cmd(
    backend: str = typer.Option(DEFAULT_AI_BACKEND, "--backend", help="Backend engine: 'dmr' or 'ollama'."),
    delete_data: bool = typer.Option(
        False,
        "--delete-data",
        help="Also delete the persistent model storage PVC (when --backend ollama).",
    ),
) -> None:
    """Disable RAIOS Intelligence."""
    ai_disable(backend=backend, delete_data=delete_data)


# --------------------------------------------------
# Multi-Cloud Compatibility: GCP (floci-gcp)
# --------------------------------------------------


@gcp_app.command("enable")
def gcp_enable_cmd(
    size: str = typer.Option("1Gi", "--size", help="Persistent PVC size for floci-gcp."),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for deployment readiness."),
) -> None:
    """Enable persistent GCP local compatibility (floci-gcp on port 4588)."""
    cloud_enable("gcp", size=size, wait=wait)


@gcp_app.command("status")
def gcp_status_cmd() -> None:
    """Show floci-gcp deployment status and endpoint."""
    cloud_status("gcp")


@gcp_app.command("endpoint")
def gcp_endpoint_cmd() -> None:
    """Print floci-gcp endpoint and SDK environment variables."""
    cloud_endpoint("gcp")


@gcp_app.command("services")
def gcp_services_cmd() -> None:
    """List supported GCP services via floci-gcp."""
    cloud_services("gcp")


@gcp_app.command("disable")
def gcp_disable_cmd(
    delete_data: bool = typer.Option(False, "--delete-data", help="Also delete the floci-gcp PVC."),
) -> None:
    """Disable floci-gcp (preserves PVC by default)."""
    cloud_disable("gcp", delete_data=delete_data)


# --------------------------------------------------
# Multi-Cloud Compatibility: Azure (floci-az)
# --------------------------------------------------


@azure_app.command("enable")
def azure_enable_cmd(
    size: str = typer.Option("1Gi", "--size", help="Persistent PVC size for floci-az."),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for deployment readiness."),
) -> None:
    """Enable persistent Azure local compatibility (floci-az on port 4577)."""
    cloud_enable("azure", size=size, wait=wait)


@azure_app.command("status")
def azure_status_cmd() -> None:
    """Show floci-az deployment status and endpoint."""
    cloud_status("azure")


@azure_app.command("endpoint")
def azure_endpoint_cmd() -> None:
    """Print floci-az endpoint and SDK hints."""
    cloud_endpoint("azure")


@azure_app.command("services")
def azure_services_cmd() -> None:
    """List supported Azure services via floci-az."""
    cloud_services("azure")


@azure_app.command("disable")
def azure_disable_cmd(
    delete_data: bool = typer.Option(False, "--delete-data", help="Also delete the floci-az PVC."),
) -> None:
    """Disable floci-az (preserves PVC by default)."""
    cloud_disable("azure", delete_data=delete_data)


# --------------------------------------------------
# RAIOS Lakehouse (In-Process DuckDB over Silo S3)
# --------------------------------------------------


@lakehouse_app.command("status")
def lakehouse_status_cmd() -> None:
    """Show RAIOS Lakehouse (DuckDB) engine status, Silo S3 buckets, and queryable datasets."""
    lakehouse_status()


@lakehouse_app.command("tables")
def lakehouse_tables_cmd() -> None:
    """List queryable JSON, CSV, and Parquet files in Silo S3 with ready-to-run SQL."""
    lakehouse_tables()


@lakehouse_app.command("query")
def lakehouse_query_cmd(
    sql: str = typer.Argument(
        ...,
        help="DuckDB SQL query (supports s3://<bucket>/<pattern> for JSON/CSV/Parquet).",
    ),
    limit: int = typer.Option(50, "--limit", "-n", help="Max rows to display."),
) -> None:
    """Run an in-process DuckDB SQL query over Silo S3 data (0 MiB extra K8s RAM)."""
    lakehouse_query(sql, limit=limit)


# --------------------------------------------------
# Entry
# --------------------------------------------------

if __name__ == "__main__":
    app()
