from pathlib import Path
import typer
import yaml

from raioscli.control.aws import FLOCI_RESOURCE_NAME, floci_endpoint_url
from raioscli.control.db import db_create, secret_name as db_secret_name
from raioscli.control.function import function_deploy
from raioscli.control.ingress import ensure_ingress_route
from raioscli.control.job import job_delete, job_schedule
from raioscli.control.queue import queue_create, secret_name as queue_secret_name
from raioscli.control.region import get_kube_namespaces, load_region_config
from raioscli.control.storage import STORE_SECRET_NAME, storage_create
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    get_service_endpoint,
    run_kubectl,
    wait_for_rollout,
)


BUNDLE_APP_NAME = "synthetic-bank"
BUNDLE_CONFIGMAP_NAME = "synthetic-bank-code"
BUNDLE_PORT = 8000
BANK_DB_NAME = "bank"
BANK_QUEUE_NAME = "transactions"
BANK_BUCKET_NAME = "statements"
BANK_JOB_NAME = "reconciliation"
BANK_FUNCTION_NAME = "process-transfer"
PYTHON_RUNTIME_IMAGE = "python:3.12-slim"


def _load_bank_app_source() -> str:
    app_file = Path(__file__).resolve().parents[1] / "bundles" / "synthetic_bank_app.py"
    return app_file.read_text(encoding="utf-8")


def _load_bank_ui_source() -> str:
    ui_file = Path(__file__).resolve().parents[1] / "bundles" / "raios_bank_ui.html"
    return ui_file.read_text(encoding="utf-8")


def build_synthetic_bank_manifests(
    *,
    workloads_namespace: str,
    system_namespace: str,
    app_source: str | None = None,
    ui_source: str | None = None,
    region_name: str | None = None,
) -> str:
    """
    Build Kubernetes YAML manifests (ConfigMap, ClusterIP Service, Deployment)
    for the RAIOS Bank API + Internet Banking UI wired to PostgreSQL, Redis, MinIO, and Floci.
    """
    source = app_source if app_source is not None else _load_bank_app_source()
    ui_html = ui_source if ui_source is not None else _load_bank_ui_source()
    if region_name is None:
        cfg = load_region_config(required=False)
        region_name = (cfg.get("region") or {}).get("name", "ap-sg-1")
    floci_url = floci_endpoint_url(system_namespace)

    labels = {
        "app": BUNDLE_APP_NAME,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "application",
        "raios.io/bundle": BUNDLE_APP_NAME,
    }

    docs = [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": BUNDLE_CONFIGMAP_NAME,
                "namespace": workloads_namespace,
                "labels": labels,
            },
            "data": {
                "app.py": source,
                "index.html": ui_html,
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": BUNDLE_APP_NAME,
                "namespace": workloads_namespace,
                "labels": labels,
            },
            "spec": {
                "type": "ClusterIP",
                "selector": {"app": BUNDLE_APP_NAME},
                "ports": [
                    {
                        "name": "http",
                        "port": BUNDLE_PORT,
                        "targetPort": "http",
                    }
                ],
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "name": BUNDLE_APP_NAME,
                "namespace": workloads_namespace,
                "labels": labels,
            },
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": {"app": BUNDLE_APP_NAME}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "name": "bank-api",
                                "image": PYTHON_RUNTIME_IMAGE,
                                "workingDir": "/app",
                                "command": [
                                    "sh",
                                    "-c",
                                    (
                                        "pip install --no-cache-dir --quiet "
                                        "fastapi uvicorn psycopg2-binary redis boto3 && "
                                        "exec uvicorn app:app --host 0.0.0.0 --port 8000"
                                    ),
                                ],
                                "ports": [
                                    {"name": "http", "containerPort": BUNDLE_PORT}
                                ],
                                "env": [
                                    {"name": "STATEMENTS_BUCKET", "value": BANK_BUCKET_NAME},
                                    {"name": "FLOCI_ENDPOINT", "value": floci_url},
                                    {"name": "TRANSFER_FUNCTION", "value": BANK_FUNCTION_NAME},
                                    {"name": "RAIOS_REGION", "value": region_name},
                                    {
                                        "name": "POD_NAME",
                                        "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}},
                                    },
                                ],
                                "envFrom": [
                                    {"secretRef": {"name": db_secret_name(BANK_DB_NAME)}},
                                    {"secretRef": {"name": queue_secret_name(BANK_QUEUE_NAME)}},
                                    {"secretRef": {"name": STORE_SECRET_NAME}},
                                ],
                                "resources": {
                                    "requests": {"cpu": "100m", "memory": "192Mi"},
                                    "limits": {"cpu": "500m", "memory": "512Mi"},
                                },
                                "startupProbe": {
                                    "httpGet": {"path": "/health", "port": "http"},
                                    "failureThreshold": 36,
                                    "periodSeconds": 5,
                                    "timeoutSeconds": 5,
                                },
                                "readinessProbe": {
                                    "httpGet": {"path": "/ready", "port": "http"},
                                    "initialDelaySeconds": 5,
                                    "periodSeconds": 10,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "livenessProbe": {
                                    "httpGet": {"path": "/health", "port": "http"},
                                    "initialDelaySeconds": 20,
                                    "periodSeconds": 15,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "volumeMounts": [
                                    {"name": "code", "mountPath": "/app"}
                                ],
                            }
                        ],
                        "volumes": [
                            {
                                "name": "code",
                                "configMap": {"name": BUNDLE_CONFIGMAP_NAME},
                            }
                        ],
                    },
                },
            },
        },
    ]

    return yaml.safe_dump_all(docs, sort_keys=False)


def _floci_is_deployed(*, system_namespace: str, context: str) -> bool:
    res = run_kubectl(
        "get",
        "deployment",
        FLOCI_RESOURCE_NAME,
        "-n",
        system_namespace,
        context=context,
    )
    return res.returncode == 0


def deploy_synthetic_bank(*, wait: bool = True, timeout: str = "240s") -> None:
    """
    One-click deployment workflow for the Synthetic Bank reference bundle:
      1. Ensure PostgreSQL 'bank' database
      2. Ensure Redis 'transactions' queue
      3. Ensure MinIO 'statements' bucket
      4. Deploy Synthetic Bank API (ConfigMap + Deployment + Service)
      5. Schedule 'reconciliation' CronJob
      6. Deploy 'process-transfer' function (when Floci is enabled)
      7. Wait for rollout and report endpoints
    """
    context, system_ns, workloads_ns = get_kube_namespaces()

    print()
    print("[RAIOS] Deploying Synthetic Bank bundle...")
    print("[RAIOS] Step 1/6: Ensuring PostgreSQL database 'bank'...")
    db_create(BANK_DB_NAME, wait=wait)

    print("[RAIOS] Step 2/6: Ensuring Redis queue 'transactions'...")
    queue_create(BANK_QUEUE_NAME, wait=wait)

    print("[RAIOS] Step 3/6: Ensuring object storage bucket 'statements'...")
    storage_create(BANK_BUCKET_NAME, wait=wait)

    print("[RAIOS] Step 4/6: Deploying Synthetic Bank API...")
    manifest = build_synthetic_bank_manifests(
        workloads_namespace=workloads_ns,
        system_namespace=system_ns,
    )
    res = apply_manifest_yaml(manifest, namespace=workloads_ns, context=context)
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    print("[RAIOS] Step 5/6: Scheduling 'reconciliation' CronJob & transfer function...")
    job_schedule(
        BANK_JOB_NAME,
        cron="0 2 * * *",
        command="echo 'Synthetic Bank daily reconciliation complete'",
    )

    if _floci_is_deployed(system_namespace=system_ns, context=context):
        function_deploy(BANK_FUNCTION_NAME)
        fn_status = f"deployed ({BANK_FUNCTION_NAME})"
    else:
        print(
            "[RAIOS] Floci is not enabled; skipping 'process-transfer' function "
            "(run 'raios aws enable' then 'raios function deploy process-transfer' to enable)."
        )
        fn_status = "skipped (Floci not enabled)"

    if wait:
        print(f"[RAIOS] Step 6/6: Waiting for deployment/{BUNDLE_APP_NAME} rollout...")
        rollout = wait_for_rollout(
            BUNDLE_APP_NAME,
            namespace=workloads_ns,
            context=context,
            timeout=timeout,
        )
        if rollout.stdout:
            print(rollout.stdout.strip())
        if rollout.returncode != 0:
            if rollout.stderr:
                print(rollout.stderr.strip())
            raise typer.Exit(code=1)

    endpoint = get_service_endpoint(BUNDLE_APP_NAME, namespace=workloads_ns, context=context)
    ingress_url = ensure_ingress_route(BUNDLE_APP_NAME, port=BUNDLE_PORT, namespace=workloads_ns)

    print()
    print("SYNTHETIC BANK DEPLOYED")
    print("-" * 56)
    print(f"Application     : deployment/{BUNDLE_APP_NAME} ({workloads_ns})")
    print(f"Database        : {BANK_DB_NAME} (PostgreSQL)")
    print(f"Queue           : {BANK_QUEUE_NAME} (Redis)")
    print(f"Object Storage  : {BANK_BUCKET_NAME} (MinIO S3)")
    print(f"CronJob         : {BANK_JOB_NAME} (0 2 * * *)")
    print(f"Function        : {fn_status}")
    if endpoint:
        print(f"Cluster Service : {endpoint}")
    print(
        f"Local Access    : kubectl -n {workloads_ns} port-forward "
        f"svc/{BUNDLE_APP_NAME} {BUNDLE_PORT}:{BUNDLE_PORT}"
    )
    print(f"RAIOS Bank UI   : {ingress_url or f'http://synthetic-bank.localhost:8090'}/  (or http://localhost:{BUNDLE_PORT}/)")
    print(f"API Docs        : {(ingress_url or f'http://localhost:{BUNDLE_PORT}')}/docs")
    print()


def delete_synthetic_bank() -> None:
    """
    Remove Synthetic Bank API and reconciliation CronJob.
    Preserves stateful services (bank DB, transactions queue, statements bucket).
    """
    context, _, workloads_ns = get_kube_namespaces()
    res = run_kubectl(
        "delete",
        "deployment,service,configmap",
        "-n",
        workloads_ns,
        "-l",
        f"raios.io/bundle={BUNDLE_APP_NAME}",
        "--ignore-not-found=true",
        context=context,
    )
    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        if res.stderr:
            print(res.stderr.strip())
        raise typer.Exit(code=1)

    job_delete(BANK_JOB_NAME)
    print(
        "[RAIOS] Synthetic Bank app and reconciliation job deleted "
        "(stateful services 'bank', 'transactions', and 'statements' preserved)."
    )
