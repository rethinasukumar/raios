import typer

from raioscli.control.ai import (
    ai_enable,
    ai_list_model_names,
    ai_pull,
)
from raioscli.control.aws import aws_enable
from raioscli.control.console_daemon import (
    CONSOLE_HOST,
    CONSOLE_PORT,
    start_console_background,
)
from raioscli.control.diagnose import DEFAULT_DIAGNOSE_MODEL
from raioscli.control.metrics import metrics_enable
from raioscli.control.multicloud import cloud_enable
from raioscli.control.region import load_region_config
from raioscli.providers.kubernetes import (
    context_exists,
    default_storage_class,
    docker_available,
    ensure_namespace,
    is_available,
    kubernetes_version,
)


def deploy_region(
    filename: str = "region.yaml",
    *,
    with_ai: bool = True,
    ai_model: str = DEFAULT_DIAGNOSE_MODEL,
    with_aws: bool = True,
    with_multicloud: bool = False,
    with_metrics: bool = True,
    with_console: bool = True,
    console_port: int = CONSOLE_PORT,
) -> None:
    """
    Bootstrap the RAIOS region on Docker Desktop's built-in Kubernetes cluster:
    validates Docker + Kubernetes readiness, ensures raios-system and
    raios-workloads namespaces exist, enables Floci AWS compatibility (default)
    and optional GCP/Azure emulators, and enables RAIOS Intelligence with a tiny
    local model for operational diagnostics.
    """
    cfg = load_region_config(filename, required=True)
    region_name = cfg["region"]["name"]
    engine = cfg["runtime"]["engine"]
    context = cfg["kubernetes"]["context"]
    system_ns = cfg["kubernetes"]["system_namespace"]
    workloads_ns = cfg["kubernetes"]["workloads_namespace"]

    print()
    print(f"[RAIOS] Bootstrapping region '{region_name}' on Docker Desktop ({engine})...")

    if not docker_available():
        print("[RAIOS] Docker Desktop engine is not running or unreachable.")
        raise typer.Exit(code=1)

    if not context_exists(context):
        print(f"[RAIOS] Kubernetes context '{context}' not found.")
        print("[RAIOS] Enable Kubernetes in Docker Desktop Settings -> Kubernetes.")
        raise typer.Exit(code=1)

    if not is_available(context=context):
        print(f"[RAIOS] Kubernetes cluster for context '{context}' is not ready.")
        raise typer.Exit(code=1)

    for ns in (system_ns, workloads_ns):
        ns_result = ensure_namespace(namespace=ns, context=context)
        if ns_result.returncode != 0:
            print(f"[RAIOS] Failed to prepare namespace '{ns}': {ns_result.stderr.strip()}")
            raise typer.Exit(code=1)
        if ns_result.stdout:
            print(f"[RAIOS] {ns_result.stdout.strip()}")

    aws_label = "Disabled (--no-aws)"
    if with_aws or with_multicloud:
        print("[RAIOS] Enabling AWS compatibility (Floci + persistent PVC)...")
        aws_enable(wait=True)
        aws_label = "Enabled (Floci :4566)"

    mc_label = "Opt-in (use --with-multicloud or raios gcp/azure enable)"
    if with_multicloud:
        print("[RAIOS] Enabling GCP (floci-gcp) & Azure (floci-az)...")
        cloud_enable("gcp", wait=True)
        cloud_enable("azure", wait=True)
        mc_label = "Enabled (GCP :4588, Azure :4577)"

    ai_status_label = "Disabled (--no-ai)"
    if with_ai:
        print(f"[RAIOS] Enabling RAIOS Intelligence (Docker Model Runner, default model: {ai_model})...")
        try:
            ai_enable(wait=True)
            cached = ai_list_model_names()
            if not any(ai_model in m for m in cached):
                ai_pull(ai_model)
            else:
                print(f"[RAIOS] Model '{ai_model}' already cached in Docker Model Runner.")
            ai_status_label = f"Enabled (Docker Model Runner, {ai_model})"
        except (SystemExit, typer.Exit, Exception):
            print("[RAIOS] Note: Docker Model Runner unavailable; continuing without AI (deterministic diagnose still active).")
            ai_status_label = "Unavailable (deterministic diagnose active)"

    metrics_label = "Disabled (--no-metrics)"
    if with_metrics:
        print("[RAIOS] Enabling Ultra-Thin Metrics (metrics-server ~30 MiB)...")
        try:
            metrics_enable(wait=False)
            metrics_label = "Enabled (metrics-server ~30 MiB)"
        except (SystemExit, typer.Exit, Exception):
            print("[RAIOS] Note: metrics-server setup skipped; run 'raios metrics enable' later.")
            metrics_label = "Unavailable (run 'raios metrics enable')"

    console_label = "Disabled (--no-console)"
    if with_console:
        if start_console_background(host=CONSOLE_HOST, port=console_port):
            console_label = f"http://{CONSOLE_HOST}:{console_port}/console (background)"
        else:
            console_label = "Failed to start (run 'raios console' manually)"

    k8s_ver = kubernetes_version(context=context) or "unknown"
    sc_name = default_storage_class(context=context) or "none detected"

    print()
    print("RAIOS REGION DEPLOYED")
    print("-" * 56)
    print(f"Region              : {region_name}")
    print(f"Provider            : {cfg['region']['provider']} ({engine})")
    print(f"Context             : {context}")
    print(f"Kubernetes Version  : {k8s_ver}")
    print(f"Default StorageClass: {sc_name}")
    print(f"System Namespace    : {system_ns}")
    print(f"Workloads Namespace : {workloads_ns}")
    print(f"AWS Compatibility   : {aws_label}")
    print(f"GCP & Azure         : {mc_label}")
    print(f"RAIOS Intelligence  : {ai_status_label}")
    print(f"RAIOS Metrics       : {metrics_label}")
    print(f"RAIOS Console UI    : {console_label}")
    print()
