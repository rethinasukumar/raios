import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hmac
import json
from pathlib import Path
import tempfile
from threading import RLock
import time
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import BaseModel, Field
import typer

from raioscli.control.ai import (
    AI_RESOURCE_NAME,
    DMR_CLUSTER_ENDPOINT,
    DMR_HOST_ENDPOINT,
    ai_disable,
    ai_enable,
    ai_pull,
    dmr_available,
    dmr_list_model_names,
)
from raioscli.control.app import APP_CATALOG, app_delete, app_deploy, app_scale
from raioscli.control.aws import (
    FLOCI_IMAGE,
    FLOCI_RESOURCE_NAME,
    FLOCI_VERSION,
    aws_disable,
    aws_enable,
    floci_endpoint_url,
)
from raioscli.control.compute import (
    compute_create,
    compute_delete,
    compute_start,
    compute_stop,
)
from raioscli.control.db import db_create, db_delete, db_insights_data
from raioscli.control.diagnose import build_diagnosis_report
from raioscli.control.docdb import FERRETDB_PORT, docdb_create, docdb_delete, docdb_insights_data
from raioscli.control.fiber import (
    fiber_failover,
    fiber_init,
    fiber_peer_add,
    fiber_peer_remove,
    fiber_status_data,
    get_local_fiber_token,
    local_fiber_identity,
)
from raioscli.control.function import function_delete, function_deploy
from raioscli.control.iam import (
    iam_role_create,
    iam_role_delete,
    iam_user_create,
    iam_user_delete,
    list_iam_roles_data,
    list_iam_users_data,
)
from raioscli.control.ingress import (
    INGRESS_DEFAULT_PORT,
    ingress_delete,
    ingress_disable,
    ingress_enable,
    ingress_expose,
    ingress_list_data,
)
from raioscli.control.job import job_create, job_delete, job_schedule
from raioscli.control.lakehouse import lakehouse_query_data, lakehouse_status_data
from raioscli.control.lifecycle import region_restart, region_start, region_stop
from raioscli.control.metrics import collect_cluster_metrics, metrics_disable, metrics_enable
from raioscli.control.multicloud import (
    CLOUD_SPECS,
    cloud_disable,
    cloud_enable,
    cloud_endpoint_url,
)
from raioscli.control.network import (
    list_vpc_and_security_groups,
    sg_allow,
    sg_delete,
)
from raioscli.control.queue import queue_create, queue_delete
from raioscli.control.region import get_kube_namespaces, load_region_config
from raioscli.control.registry import (
    REGISTRY_PORT,
    registry_disable,
    registry_enable,
    registry_status_data,
)
from raioscli.control.snapshot import (
    _dir_size,
    _format_bytes,
    snapshot_create,
    snapshot_delete,
    snapshot_import,
    snapshot_restore,
    snapshot_show,
    snapshots_root,
)
from raioscli.control.storage import STORE_RESOURCE_NAME, s3_endpoint_url, storage_create, storage_delete
from raioscli.control.visibility import fetch_workload_logs
from raioscli.control.volume import volume_create, volume_delete
from raioscli.control.ztrust import (
    evaluate_ztrust_policy,
    landing_zone_deploy,
    landing_zone_destroy,
    run_ztrust_audit,
    vpc_create,
    vpc_delete,
)
from raioscli.providers import kubernetes as k8s


router = APIRouter()


# --------------------------------------------------
# Operation Tracking (Created, Starting, Ready, Failed)
# --------------------------------------------------

OperationState = Literal["Created", "Starting", "Ready", "Failed"]


class OperationRecord(BaseModel):
    id: str
    request_id: str
    resource_type: str
    resource_name: str
    action: str
    state: OperationState
    message: str = ""
    created_at: datetime
    updated_at: datetime


_ops_lock = RLock()
_operations: dict[str, OperationRecord] = {}
_cache_lock = RLock()
_console_snapshot_cache: dict[str, Any] = {"ts": 0.0, "data": None}
CONSOLE_CACHE_TTL_SECONDS = 15.0


def _invalidate_console_cache() -> None:
    with _cache_lock:
        _console_snapshot_cache["ts"] = 0.0
        _console_snapshot_cache["data"] = None


def reset_operations() -> None:
    with _ops_lock:
        _operations.clear()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _start_operation(resource_type: str, resource_name: str, action: str) -> OperationRecord:
    now = _utc_now()
    rec = OperationRecord(
        id=str(uuid4()),
        request_id=str(uuid4()),
        resource_type=resource_type,
        resource_name=resource_name,
        action=action,
        state="Starting",
        message=f"{action} {resource_type} '{resource_name}'",
        created_at=now,
        updated_at=now,
    )
    with _ops_lock:
        _operations[rec.id] = rec
    return rec


def _finish_operation(op: OperationRecord, *, state: OperationState, message: str = "") -> OperationRecord:
    updated = op.model_copy(
        update={
            "state": state,
            "message": message or op.message,
            "updated_at": _utc_now(),
        }
    )
    with _ops_lock:
        _operations[op.id] = updated
    return updated


def _run_tracked(resource_type: str, resource_name: str, action: str, fn) -> OperationRecord:
    _invalidate_console_cache()
    op = _start_operation(resource_type, resource_name, action)
    try:
        fn()
    except HTTPException as exc:
        _finish_operation(op, state="Failed", message=str(exc.detail))
        raise
    except (SystemExit, typer.Exit) as exc:
        code = getattr(exc, "exit_code", getattr(exc, "code", 1))
        msg = f"{action} {resource_type} '{resource_name}' failed (exit code {code})"
        _finish_operation(op, state="Failed", message=msg)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=msg,
        ) from exc
    except Exception as exc:
        _finish_operation(op, state="Failed", message=str(exc))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    _invalidate_console_cache()
    return _finish_operation(op, state="Ready", message=f"{action} {resource_type} '{resource_name}' completed")


# --------------------------------------------------
# Request Models
# --------------------------------------------------


class AppCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    image: str | None = None
    port: int = 80
    replicas: int = 1
    namespace: str | None = None
    wait: bool = False


class InstanceCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    os_name: str = "ubuntu"
    size: str = "small"
    disk: str = "2Gi"
    wait: bool = False


class JobCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    image: str = "busybox:1.36"
    command: str = "echo 'RAIOS job completed'"
    cron: str | None = None


class FunctionCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    runtime: str = "python3.12"
    handler: str = "index.handler"


class DatabaseCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    engine: str = "postgres"
    size: str = "1Gi"
    wait: bool = False


class LakehouseQueryRequest(BaseModel):
    sql: str = Field(min_length=1)
    limit: int = Field(default=200, ge=1, le=5000)


class QueueCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    persist: bool = True
    size: str = "512Mi"
    wait: bool = False


class StorageCreateRequest(BaseModel):
    bucket: str = Field(min_length=3)
    wait: bool = False


class VolumeCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    size: str = "1Gi"


class ModelPullRequest(BaseModel):
    model: str = Field(min_length=1)


class SnapshotCreateRequest(BaseModel):
    name: str | None = None
    overwrite: bool = False


class IngressRouteRequest(BaseModel):
    name: str = Field(min_length=1)
    port: int = 8000
    service: str | None = None
    namespace: str | None = None
    peers: list[str] | None = None
    policy: str = "failover"


class ZTrustCheckRequest(BaseModel):
    principal: str = Field(min_length=1)
    action: str = Field(min_length=1)
    environment: str = Field(min_length=1)


class SecurityGroupRuleRequest(BaseModel):
    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    port: int = 5432
    namespace: str = "raios-dev"
    protocol: str = "TCP"


class VpcCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    pss_enforce: str = "restricted"
    cpu_limit: str = "2"
    mem_limit: str = "2Gi"


class IamUserRequest(BaseModel):
    username: str = Field(min_length=1)
    role: str = "viewer"
    env: str = "dev"


class IamRoleRequest(BaseModel):
    name: str = Field(min_length=1)
    actions: list[str] = Field(min_length=1)


class FiberPeerRequest(BaseModel):
    region: str = Field(min_length=1)
    url: str = Field(min_length=1)
    token: str = Field(min_length=1)


class FiberFailoverRequest(BaseModel):
    app_name: str = Field(min_length=1)
    to_region: str = Field(min_length=1)


class FiberScaleRequest(BaseModel):
    name: str = Field(min_length=1)
    replicas: int = Field(ge=0)


class FiberReceiveBackupRequest(BaseModel):
    snapshot_name: str = Field(min_length=1)
    archive_b64: str = Field(min_length=1)
    restore: bool = True
    deploy_app: str | None = None


# --------------------------------------------------
# Discovery Helpers (RAIOS ownership labels)
# --------------------------------------------------


def _kubectl_items(kind: str, *, namespace: str, context: str, selector: str) -> list[dict[str, Any]]:
    res = k8s.run_kubectl(
        "get",
        kind,
        "-n",
        namespace,
        "-l",
        selector,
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


def _deployment_state(item: dict[str, Any]) -> str:
    spec = item.get("spec") or {}
    st = item.get("status") or {}
    desired = spec.get("replicas", 1)
    ready = st.get("readyReplicas", 0)
    if desired == 0:
        return "Stopped"
    if ready >= desired:
        return "Ready"
    if st.get("unavailableReplicas", 0) > 0:
        return "Starting"
    return "Degraded"


# --------------------------------------------------
# Platform Health & Region Overview
# --------------------------------------------------


@router.get("/ready", tags=["default"])
def platform_ready() -> dict[str, Any]:
    context, system_ns, workloads_ns = get_kube_namespaces()
    cluster_ok = k8s.is_available(context=context)
    return {
        "status": "Ready" if cluster_ok else "Degraded",
        "context": context,
        "kubernetes_version": k8s.kubernetes_version(context=context) if cluster_ok else None,
        "default_storage_class": k8s.default_storage_class(context=context) if cluster_ok else None,
        "namespaces": {
            system_ns: k8s.namespace_exists(system_ns, context=context) if cluster_ok else False,
            workloads_ns: k8s.namespace_exists(workloads_ns, context=context) if cluster_ok else False,
        },
    }


_default_sc_cache: dict[str, str | None] = {}


@router.get("/platform/overview", tags=["region"])
def platform_overview() -> dict[str, Any]:
    cfg = load_region_config(required=False)
    context, system_ns, workloads_ns = get_kube_namespaces()

    k8s_nodes: list[dict[str, Any]] = []
    res = k8s.run_kubectl("get", "nodes", "-o", "json", context=context, timeout=10)
    cluster_ok = res.returncode == 0
    if cluster_ok and res.stdout.strip():
        try:
            for node in json.loads(res.stdout).get("items") or []:
                meta = node.get("metadata") or {}
                st = node.get("status") or {}
                conds = {c["type"]: c["status"] for c in (st.get("conditions") or [])}
                k8s_nodes.append(
                    {
                        "name": meta.get("name"),
                        "state": "Ready" if conds.get("Ready") == "True" else "Degraded",
                        "version": (st.get("nodeInfo") or {}).get("kubeletVersion"),
                    }
                )
        except json.JSONDecodeError:
            pass

    docker_ok = True if cluster_ok else k8s.docker_available()
    k8s_ver = k8s_nodes[0]["version"] if k8s_nodes else (k8s.kubernetes_version(context=context) if cluster_ok else None)
    if cluster_ok and context not in _default_sc_cache:
        _default_sc_cache[context] = k8s.default_storage_class(context=context)
    sc_name = _default_sc_cache.get(context) if cluster_ok else None

    return {
        "region": cfg["region"],
        "runtime": cfg["runtime"],
        "kubernetes": {
            "context": context,
            "ready": cluster_ok,
            "docker_ready": docker_ok,
            "version": k8s_ver,
            "default_storage_class": sc_name,
            "system_namespace": system_ns,
            "workloads_namespace": workloads_ns,
            "nodes": k8s_nodes,
        },
    }


@router.post("/region/stop", response_model=OperationRecord, tags=["region"])
def stop_region_api() -> OperationRecord:
    return _run_tracked(
        "region",
        "local-region",
        "stop",
        lambda: region_stop(stop_console=False),
    )


@router.post("/region/start", response_model=OperationRecord, tags=["region"])
def start_region_api(all_workloads: bool = False) -> OperationRecord:
    return _run_tracked(
        "region",
        "local-region",
        "start",
        lambda: region_start(wait=False, with_console=False, all_workloads=all_workloads),
    )


@router.post("/region/restart", response_model=OperationRecord, tags=["region"])
def restart_region_api() -> OperationRecord:
    return _run_tracked(
        "region",
        "local-region",
        "restart",
        lambda: region_restart(wait=False, with_console=False),
    )


# --------------------------------------------------
# Applications API (/apps)
# --------------------------------------------------


@router.get("/apps", tags=["apps"])
def list_apps() -> list[dict[str, Any]]:
    context, system_ns, workloads_ns = get_kube_namespaces()
    res = k8s.run_kubectl(
        "get",
        "deployments",
        "-A",
        "-l",
        "app.kubernetes.io/managed-by=raios",
        "-o",
        "json",
        context=context,
    )
    items: list[dict[str, Any]] = []
    if res.returncode == 0 and res.stdout.strip():
        try:
            items = json.loads(res.stdout).get("items") or []
        except json.JSONDecodeError:
            items = []
    return [
        {
            "name": (i.get("metadata") or {}).get("name"),
            "namespace": (i.get("metadata") or {}).get("namespace") or workloads_ns,
            "state": _deployment_state(i),
            "replicas": (i.get("spec") or {}).get("replicas", 1),
            "ready_replicas": (i.get("status") or {}).get("readyReplicas", 0),
        }
        for i in items
        if (i.get("metadata") or {}).get("namespace") != system_ns
    ]


@router.post("/apps", response_model=OperationRecord, status_code=201, tags=["apps"])
def create_app(req: AppCreateRequest) -> OperationRecord:
    if not req.image and req.name not in APP_CATALOG:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown app '{req.name}'. Available catalog: {', '.join(sorted(APP_CATALOG))}, or pass 'image'.",
        )
    return _run_tracked(
        "application",
        req.name,
        "deploy",
        lambda: app_deploy(
            req.name,
            image=req.image,
            port=req.port,
            replicas=req.replicas,
            namespace=req.namespace,
            wait=req.wait,
        ),
    )


@router.delete("/apps/{name}", response_model=OperationRecord, tags=["apps"])
def remove_app(name: str, namespace: str | None = None) -> OperationRecord:
    return _run_tracked(
        "application",
        name,
        "delete",
        lambda: app_delete(name, namespace=namespace),
    )


# --------------------------------------------------
# VM-Style Compute Instances API (/instances)
# --------------------------------------------------


@router.get("/instances", tags=["compute"])
def list_instances() -> list[dict[str, Any]]:
    context, _, workloads_ns = get_kube_namespaces()
    items = _kubectl_items(
        "statefulsets",
        namespace=workloads_ns,
        context=context,
        selector="raios.io/resource-type=instance",
    )
    return [
        {
            "name": ((i.get("metadata") or {}).get("labels") or {}).get("raios.io/instance")
            or (i.get("metadata") or {}).get("name"),
            "os": ((i.get("metadata") or {}).get("labels") or {}).get("raios.io/os", "linux"),
            "size": ((i.get("metadata") or {}).get("labels") or {}).get("raios.io/size", "small"),
            "state": _deployment_state(i),
            "replicas": (i.get("spec") or {}).get("replicas", 1),
        }
        for i in items
    ]


@router.post("/instances", response_model=OperationRecord, status_code=201, tags=["compute"])
def create_instance(req: InstanceCreateRequest) -> OperationRecord:
    return _run_tracked(
        "instance",
        req.name,
        "create",
        lambda: compute_create(
            req.name,
            os_name=req.os_name,
            size=req.size,
            disk=req.disk,
            wait=req.wait,
        ),
    )


@router.post("/instances/{name}/start", response_model=OperationRecord, tags=["compute"])
def start_instance(name: str) -> OperationRecord:
    return _run_tracked("instance", name, "start", lambda: compute_start(name, wait=False))


@router.post("/instances/{name}/stop", response_model=OperationRecord, tags=["compute"])
def stop_instance(name: str) -> OperationRecord:
    return _run_tracked("instance", name, "stop", lambda: compute_stop(name))


@router.delete("/instances/{name}", response_model=OperationRecord, tags=["compute"])
def remove_instance(name: str, delete_data: bool = False) -> OperationRecord:
    return _run_tracked(
        "instance",
        name,
        "delete",
        lambda: compute_delete(name, delete_data=delete_data),
    )


# --------------------------------------------------
# Jobs API (/jobs)
# --------------------------------------------------


@router.get("/jobs", tags=["jobs"])
def list_jobs() -> list[dict[str, Any]]:
    context, _, workloads_ns = get_kube_namespaces()
    results: list[dict[str, Any]] = []
    for kind, jtype in (("jobs", "Job"), ("cronjobs", "CronJob")):
        items = _kubectl_items(
            kind,
            namespace=workloads_ns,
            context=context,
            selector="raios.io/resource-type=job",
        )
        for item in items:
            meta = item.get("metadata") or {}
            spec = item.get("spec") or {}
            st = item.get("status") or {}
            results.append(
                {
                    "name": (meta.get("labels") or {}).get("raios.io/job") or meta.get("name"),
                    "resource": meta.get("name"),
                    "kind": jtype,
                    "schedule": spec.get("schedule"),
                    "state": "Ready" if jtype == "CronJob" or st.get("succeeded", 0) > 0 else "Starting",
                }
            )
    return results


@router.post("/jobs", response_model=OperationRecord, status_code=201, tags=["jobs"])
def create_job(req: JobCreateRequest) -> OperationRecord:
    if req.cron:
        return _run_tracked(
            "cronjob",
            req.name,
            "schedule",
            lambda: job_schedule(req.name, cron=req.cron, image=req.image, command=req.command),
        )
    return _run_tracked(
        "job",
        req.name,
        "create",
        lambda: job_create(req.name, image=req.image, command=req.command),
    )


@router.delete("/jobs/{name}", response_model=OperationRecord, tags=["jobs"])
def remove_job(name: str) -> OperationRecord:
    return _run_tracked("job", name, "delete", lambda: job_delete(name))


# --------------------------------------------------
# Functions API (/functions)
# --------------------------------------------------


@router.get("/functions", tags=["functions"])
def list_functions() -> list[dict[str, Any]]:
    context, system_ns, _ = get_kube_namespaces()
    res = k8s.exec_command(
        f"deployment/{FLOCI_RESOURCE_NAME}",
        ["aws", "--endpoint-url", "http://127.0.0.1:4566", "lambda", "list-functions"],
        namespace=system_ns,
        context=context,
        container="awscli",
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []
    try:
        fns = json.loads(res.stdout).get("Functions") or []
    except json.JSONDecodeError:
        return []
    return [
        {
            "name": fn.get("FunctionName"),
            "runtime": fn.get("Runtime"),
            "handler": fn.get("Handler"),
            "state": "Ready",
        }
        for fn in fns
    ]


@router.post("/functions", response_model=OperationRecord, status_code=201, tags=["functions"])
def create_function(req: FunctionCreateRequest) -> OperationRecord:
    return _run_tracked(
        "function",
        req.name,
        "deploy",
        lambda: function_deploy(req.name, runtime=req.runtime, handler=req.handler),
    )


@router.delete("/functions/{name}", response_model=OperationRecord, tags=["functions"])
def remove_function(name: str) -> OperationRecord:
    return _run_tracked("function", name, "delete", lambda: function_delete(name))


# --------------------------------------------------
# Databases API (/databases)
# --------------------------------------------------


@router.get("/databases", tags=["databases"])
def list_databases() -> list[dict[str, Any]]:
    context, _, workloads_ns = get_kube_namespaces()
    items = _kubectl_items(
        "statefulsets",
        namespace=workloads_ns,
        context=context,
        selector="raios.io/resource-type=database",
    )
    results: list[dict[str, Any]] = []
    for i in items:
        meta = i.get("metadata") or {}
        labels = meta.get("labels") or {}
        engine = labels.get("raios.io/engine") or "postgresql"
        port = 3306 if engine == "mysql" else 5432
        results.append(
            {
                "name": labels.get("raios.io/database") or meta.get("name"),
                "engine": engine,
                "state": _deployment_state(i),
                "endpoint": f"{meta.get('name')}.{workloads_ns}.svc.cluster.local:{port}",
            }
        )
    return results


@router.post("/databases", response_model=OperationRecord, status_code=201, tags=["databases"])
def create_database(req: DatabaseCreateRequest) -> OperationRecord:
    return _run_tracked(
        "database",
        req.name,
        "create",
        lambda: db_create(req.name, engine=req.engine, size=req.size, wait=req.wait),
    )


@router.get("/databases/{name}/insights", tags=["databases"])
def get_database_insights(name: str) -> dict[str, Any]:
    try:
        return db_insights_data(name)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.delete("/databases/{name}", response_model=OperationRecord, tags=["databases"])
def remove_database(name: str, delete_data: bool = False) -> OperationRecord:
    return _run_tracked(
        "database",
        name,
        "delete",
        lambda: db_delete(name, delete_data=delete_data),
    )


# --------------------------------------------------
# Document Databases API (/docdbs — FerretDB v2)
# --------------------------------------------------


@router.get("/docdbs", tags=["docdbs"])
def list_docdbs() -> list[dict[str, Any]]:
    context, _, workloads_ns = get_kube_namespaces()
    items = _kubectl_items(
        "statefulsets",
        namespace=workloads_ns,
        context=context,
        selector="raios.io/resource-type=docdb",
    )
    return [
        {
            "name": ((i.get("metadata") or {}).get("labels") or {}).get("raios.io/docdb")
            or (i.get("metadata") or {}).get("name"),
            "engine": "ferretdb",
            "protocol": "mongodb",
            "state": _deployment_state(i),
            "endpoint": f"{(i.get('metadata') or {}).get('name')}.{workloads_ns}.svc.cluster.local:{FERRETDB_PORT}",
        }
        for i in items
    ]


@router.post("/docdbs", response_model=OperationRecord, status_code=201, tags=["docdbs"])
def create_docdb(req: DatabaseCreateRequest) -> OperationRecord:
    return _run_tracked(
        "docdb",
        req.name,
        "create",
        lambda: docdb_create(req.name, size=req.size, wait=req.wait),
    )


@router.get("/docdbs/{name}/insights", tags=["docdbs"])
def get_docdb_insights(name: str) -> dict[str, Any]:
    try:
        return docdb_insights_data(name)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.delete("/docdbs/{name}", response_model=OperationRecord, tags=["docdbs"])
def remove_docdb(name: str, delete_data: bool = False) -> OperationRecord:
    return _run_tracked(
        "docdb",
        name,
        "delete",
        lambda: docdb_delete(name, delete_data=delete_data),
    )


# --------------------------------------------------
# Queues API (/queues)
# --------------------------------------------------


@router.get("/queues", tags=["queues"])
def list_queues() -> list[dict[str, Any]]:
    context, _, workloads_ns = get_kube_namespaces()
    items = _kubectl_items(
        "statefulsets",
        namespace=workloads_ns,
        context=context,
        selector="raios.io/resource-type=queue",
    )
    return [
        {
            "name": ((i.get("metadata") or {}).get("labels") or {}).get("raios.io/queue")
            or (i.get("metadata") or {}).get("name"),
            "engine": "redis",
            "state": _deployment_state(i),
            "endpoint": f"{(i.get('metadata') or {}).get('name')}.{workloads_ns}.svc.cluster.local:6379",
        }
        for i in items
    ]


@router.post("/queues", response_model=OperationRecord, status_code=201, tags=["queues"])
def create_queue(req: QueueCreateRequest) -> OperationRecord:
    return _run_tracked(
        "queue",
        req.name,
        "create",
        lambda: queue_create(req.name, persist=req.persist, size=req.size, wait=req.wait),
    )


@router.delete("/queues/{name}", response_model=OperationRecord, tags=["queues"])
def remove_queue(name: str, delete_data: bool = False) -> OperationRecord:
    return _run_tracked(
        "queue",
        name,
        "delete",
        lambda: queue_delete(name, delete_data=delete_data),
    )


# --------------------------------------------------
# Storage & Volumes API (/storage, /volumes)
# --------------------------------------------------


@router.get("/storage", tags=["storage"])
def list_storage() -> dict[str, Any]:
    context, _, workloads_ns = get_kube_namespaces()
    items = _kubectl_items(
        "statefulsets",
        namespace=workloads_ns,
        context=context,
        selector="raios.io/resource-type=object-storage",
    )
    store_state = _deployment_state(items[0]) if items else "Not Deployed"

    buckets: list[str] = []
    if items:
        res = k8s.exec_command(
            f"statefulset/{STORE_RESOURCE_NAME}",
            [
                "sh",
                "-c",
                'mc alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && mc ls local',
            ],
            namespace=workloads_ns,
            context=context,
            container="mc",
        )
        if res.returncode == 0 and res.stdout.strip():
            for line in res.stdout.splitlines():
                parts = line.split()
                if parts:
                    buckets.append(parts[-1].rstrip("/"))

    volumes = _kubectl_items(
        "pvc",
        namespace=workloads_ns,
        context=context,
        selector="raios.io/resource-type=volume",
    )

    return {
        "object_store": {
            "state": store_state,
            "endpoint": s3_endpoint_url(workloads_ns),
            "buckets": buckets,
        },
        "volumes": [
            {
                "name": ((v.get("metadata") or {}).get("labels") or {}).get("raios.io/volume")
                or (v.get("metadata") or {}).get("name"),
                "state": (v.get("status") or {}).get("phase", "Pending"),
                "size": (((v.get("spec") or {}).get("resources") or {}).get("requests") or {}).get("storage"),
            }
            for v in volumes
        ],
    }


@router.post("/storage", response_model=OperationRecord, status_code=201, tags=["storage"])
def create_bucket(req: StorageCreateRequest) -> OperationRecord:
    return _run_tracked(
        "bucket",
        req.bucket,
        "create",
        lambda: storage_create(req.bucket, wait=req.wait),
    )


@router.delete("/storage/{bucket}", response_model=OperationRecord, tags=["storage"])
def remove_bucket(bucket: str, force: bool = False) -> OperationRecord:
    return _run_tracked(
        "bucket",
        bucket,
        "delete",
        lambda: storage_delete(bucket, force=force),
    )


@router.post("/volumes", response_model=OperationRecord, status_code=201, tags=["storage"])
def create_volume(req: VolumeCreateRequest) -> OperationRecord:
    return _run_tracked(
        "volume",
        req.name,
        "create",
        lambda: volume_create(req.name, size=req.size),
    )


@router.delete("/volumes/{name}", response_model=OperationRecord, tags=["storage"])
def remove_volume(name: str) -> OperationRecord:
    return _run_tracked("volume", name, "delete", lambda: volume_delete(name))


# --------------------------------------------------
# AWS Compatibility API (/aws)
# --------------------------------------------------


@router.get("/aws/status", tags=["aws"])
def get_aws_status() -> dict[str, Any]:
    context, system_ns, _ = get_kube_namespaces()
    items = _kubectl_items(
        "deployments",
        namespace=system_ns,
        context=context,
        selector="raios.io/resource-type=aws-compatibility",
    )
    return {
        "enabled": bool(items),
        "state": _deployment_state(items[0]) if items else "Disabled",
        "version": FLOCI_VERSION,
        "image": FLOCI_IMAGE,
        "endpoint": floci_endpoint_url(system_ns),
    }


@router.post("/aws/enable", response_model=OperationRecord, tags=["aws"])
def enable_aws(wait: bool = False) -> OperationRecord:
    return _run_tracked("aws-compatibility", "floci", "enable", lambda: aws_enable(wait=wait))


@router.delete("/aws", response_model=OperationRecord, tags=["aws"])
def disable_aws(delete_data: bool = False) -> OperationRecord:
    return _run_tracked(
        "aws-compatibility",
        "floci",
        "disable",
        lambda: aws_disable(delete_data=delete_data),
    )


# --------------------------------------------------
# Multi-Cloud Compatibility API (GCP & Azure)
# --------------------------------------------------


@router.get("/multicloud/status", tags=["multicloud"])
def get_multicloud_status() -> dict[str, Any]:
    context, system_ns, _ = get_kube_namespaces()
    out: dict[str, Any] = {}
    for cloud, spec in CLOUD_SPECS.items():
        items = _kubectl_items(
            "deployments",
            namespace=system_ns,
            context=context,
            selector=f"raios.io/cloud={cloud}",
        )
        out[cloud] = {
            "enabled": bool(items),
            "state": _deployment_state(items[0]) if items else "Disabled",
            "display_name": spec.display_name,
            "image": spec.image,
            "port": spec.port,
            "endpoint": cloud_endpoint_url(cloud, system_ns),
            "services": spec.services_summary,
        }
    return out


@router.post("/multicloud/{cloud}/enable", response_model=OperationRecord, tags=["multicloud"])
def enable_cloud_emulator(cloud: str, wait: bool = False) -> OperationRecord:
    if cloud not in CLOUD_SPECS:
        raise HTTPException(status_code=400, detail=f"Unsupported cloud '{cloud}' (use gcp or azure)")
    return _run_tracked(
        f"{cloud}-compatibility",
        f"floci-{cloud}",
        "enable",
        lambda: cloud_enable(cloud, wait=wait),
    )


@router.delete("/multicloud/{cloud}", response_model=OperationRecord, tags=["multicloud"])
def disable_cloud_emulator(cloud: str, delete_data: bool = False) -> OperationRecord:
    if cloud not in CLOUD_SPECS:
        raise HTTPException(status_code=400, detail=f"Unsupported cloud '{cloud}' (use gcp or azure)")
    return _run_tracked(
        f"{cloud}-compatibility",
        f"floci-{cloud}",
        "disable",
        lambda: cloud_disable(cloud, delete_data=delete_data),
    )


# --------------------------------------------------
# RAIOS Intelligence API (/ai)
# --------------------------------------------------


@router.get("/ai/status", tags=["intelligence"])
def get_ai_status() -> dict[str, Any]:
    ready = dmr_available()
    models = dmr_list_model_names() if ready else []
    return {
        "enabled": ready,
        "state": "Ready" if ready else "Disabled",
        "engine": "docker-model-runner",
        "image": "Docker Desktop Native Model Runner",
        "endpoint": DMR_HOST_ENDPOINT,
        "cluster_endpoint": DMR_CLUSTER_ENDPOINT,
        "models": models,
    }


@router.post("/ai/enable", response_model=OperationRecord, tags=["intelligence"])
def enable_ai(wait: bool = False) -> OperationRecord:
    return _run_tracked("intelligence", AI_RESOURCE_NAME, "enable", lambda: ai_enable(wait=wait))


@router.post("/ai/pull", response_model=OperationRecord, tags=["intelligence"])
def pull_ai_model(req: ModelPullRequest) -> OperationRecord:
    return _run_tracked("ai-model", req.model, "pull", lambda: ai_pull(req.model))


@router.delete("/ai", response_model=OperationRecord, tags=["intelligence"])
def disable_ai(delete_data: bool = False) -> OperationRecord:
    return _run_tracked(
        "intelligence",
        AI_RESOURCE_NAME,
        "disable",
        lambda: ai_disable(delete_data=delete_data),
    )


# --------------------------------------------------
# Unified Logs API (/logs/{name})
# --------------------------------------------------


@router.get("/logs/{name}", tags=["observability"])
def get_workload_logs(name: str, tail: int = 100) -> dict[str, Any]:
    ok, target, text = fetch_workload_logs(name, tail=tail)
    if not ok:
        raise HTTPException(status_code=404, detail=text.strip())
    return {
        "workload": name,
        "target": target,
        "tail": tail,
        "logs": text,
    }


@router.get("/diagnose/{name}", tags=["observability"])
def diagnose_workload_api(name: str, use_ai: bool = True, model: str | None = None) -> dict[str, Any]:
    return build_diagnosis_report(name, use_ai=use_ai, model=model)


# --------------------------------------------------
# Ultra-Thin Metrics API (/metrics/live)
# --------------------------------------------------


@router.get("/metrics/live", tags=["observability"])
def get_live_metrics() -> dict[str, Any]:
    return collect_cluster_metrics(record=True)


@router.post("/metrics/enable", response_model=OperationRecord, status_code=201, tags=["observability"])
def enable_metrics_api() -> OperationRecord:
    return _run_tracked(
        "metrics",
        "metrics-server",
        "enable",
        lambda: metrics_enable(wait=False),
    )


@router.delete("/metrics", response_model=OperationRecord, tags=["observability"])
def disable_metrics_api() -> OperationRecord:
    return _run_tracked(
        "metrics",
        "metrics-server",
        "disable",
        metrics_disable,
    )


# --------------------------------------------------
# Local Ingress & DNS API (/ingress)
# --------------------------------------------------


@router.get("/ingress", tags=["networking"])
def get_ingress_api() -> dict[str, Any]:
    return ingress_list_data()


@router.post("/ingress/enable", response_model=OperationRecord, status_code=201, tags=["networking"])
def enable_ingress_api(port: int = INGRESS_DEFAULT_PORT) -> OperationRecord:
    return _run_tracked(
        "ingress",
        "raios-ingress",
        "enable",
        lambda: ingress_enable(port=port, wait=False),
    )


@router.post("/ingress/routes", response_model=OperationRecord, status_code=201, tags=["networking"])
def expose_ingress_route_api(req: IngressRouteRequest) -> OperationRecord:
    return _run_tracked(
        "ingress-route",
        req.name,
        "expose",
        lambda: ingress_expose(
            req.name,
            service=req.service,
            port=req.port,
            namespace=req.namespace,
            peers=req.peers,
            policy=req.policy,
        ),
    )


@router.delete("/ingress/routes/{name}", response_model=OperationRecord, tags=["networking"])
def delete_ingress_route_api(name: str) -> OperationRecord:
    return _run_tracked(
        "ingress-route",
        name,
        "delete",
        lambda: ingress_delete(name),
    )


@router.delete("/ingress", response_model=OperationRecord, tags=["networking"])
def disable_ingress_api() -> OperationRecord:
    return _run_tracked(
        "ingress",
        "raios-ingress",
        "disable",
        ingress_disable,
    )


# --------------------------------------------------
# RAIOS ZTrust & Landing Zone API (/ztrust)
# --------------------------------------------------


@router.get("/ztrust/audit", tags=["security"])
def get_ztrust_audit_api() -> dict[str, Any]:
    return run_ztrust_audit()


@router.post("/ztrust/landing-zone", response_model=OperationRecord, status_code=201, tags=["security"])
def deploy_landing_zone_api() -> OperationRecord:
    return _run_tracked(
        "landing-zone",
        "dev-prod",
        "deploy",
        landing_zone_deploy,
    )


@router.delete("/ztrust/landing-zone", response_model=OperationRecord, tags=["security"])
def destroy_landing_zone_api() -> OperationRecord:
    return _run_tracked(
        "landing-zone",
        "dev-prod",
        "destroy",
        landing_zone_destroy,
    )


@router.post("/ztrust/check", tags=["security"])
def check_ztrust_policy_api(req: ZTrustCheckRequest) -> dict[str, Any]:
    return evaluate_ztrust_policy(req.principal, req.action, req.environment)


# --------------------------------------------------
# RAIOS IAM Users & Roles API (/iam/users)
# --------------------------------------------------


@router.get("/iam/users", tags=["security"])
def list_iam_users_api() -> list[dict[str, Any]]:
    return list_iam_users_data()


@router.post("/iam/users", response_model=OperationRecord, status_code=201, tags=["security"])
def create_iam_user_api(req: IamUserRequest) -> OperationRecord:
    return _run_tracked(
        "iam-user",
        req.username,
        f"assign-{req.role}-{req.env}",
        lambda: iam_user_create(req.username, role=req.role, env=req.env),
    )


@router.delete("/iam/users/{username}", response_model=OperationRecord, tags=["security"])
def delete_iam_user_api(username: str) -> OperationRecord:
    return _run_tracked(
        "iam-user",
        username,
        "delete",
        lambda: iam_user_delete(username),
    )


@router.get("/iam/roles", tags=["security"])
def list_iam_roles_api() -> list[dict[str, Any]]:
    return list_iam_roles_data()


@router.post("/iam/roles", response_model=OperationRecord, status_code=201, tags=["security"])
def create_iam_role_api(req: IamRoleRequest) -> OperationRecord:
    return _run_tracked(
        "iam-role",
        req.name,
        "create",
        lambda: iam_role_create(req.name, actions=req.actions),
    )


@router.delete("/iam/roles/{name}", response_model=OperationRecord, tags=["security"])
def delete_iam_role_api(name: str) -> OperationRecord:
    return _run_tracked(
        "iam-role",
        name,
        "delete",
        lambda: iam_role_delete(name),
    )


# --------------------------------------------------
# VPC & Security Groups API (/network/security-groups)
# --------------------------------------------------


@router.get("/network/security-groups", tags=["networking"])
def get_vpc_security_groups_api() -> dict[str, Any]:
    return list_vpc_and_security_groups()


@router.post("/network/security-groups", response_model=OperationRecord, status_code=201, tags=["networking"])
def create_sg_rule_api(req: SecurityGroupRuleRequest) -> OperationRecord:
    return _run_tracked(
        "security-group",
        f"{req.source}->{req.target}:{req.port}",
        "allow",
        lambda: sg_allow(
            req.source,
            req.target,
            port=req.port,
            namespace=req.namespace,
            protocol=req.protocol,
        ),
    )


@router.delete("/network/security-groups/{namespace}/{name}", response_model=OperationRecord, tags=["networking"])
def delete_sg_rule_api(namespace: str, name: str) -> OperationRecord:
    return _run_tracked(
        "security-group",
        f"{namespace}/{name}",
        "delete",
        lambda: sg_delete(name, namespace=namespace),
    )


@router.post("/network/vpcs", response_model=OperationRecord, status_code=201, tags=["networking"])
def create_vpc_api(req: VpcCreateRequest) -> OperationRecord:
    return _run_tracked(
        "vpc",
        req.name,
        "create",
        lambda: vpc_create(
            req.name,
            pss_enforce=req.pss_enforce,
            cpu_limit=req.cpu_limit,
            mem_limit=req.mem_limit,
        ),
    )


@router.delete("/network/vpcs/{name}", response_model=OperationRecord, tags=["networking"])
def delete_vpc_api(name: str) -> OperationRecord:
    return _run_tracked(
        "vpc",
        name,
        "delete",
        lambda: vpc_delete(name),
    )


# --------------------------------------------------
# Snapshots & Backups API (/snapshots)
# --------------------------------------------------


@router.get("/snapshots", tags=["snapshots"])
def list_snapshots_api() -> list[dict[str, Any]]:
    root = snapshots_root()
    if not root.exists():
        return []
    out: list[dict[str, Any]] = []
    for snap in sorted([p for p in root.iterdir() if p.is_dir() and (p / "manifest.json").exists()], reverse=True):
        try:
            m = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
        except Exception:
            continue
        parts = []
        if m.get("databases"):
            parts.append(f"db:{len(m['databases'])}")
        if m.get("docdbs"):
            parts.append(f"docdb:{len(m['docdbs'])}")
        if m.get("queues"):
            parts.append(f"queue:{len(m['queues'])}")
        if m.get("floci"):
            parts.append("floci")
        out.append(
            {
                "name": snap.name,
                "created_at": str(m.get("created_at", ""))[:19].replace("T", " "),
                "size": _format_bytes(_dir_size(snap)),
                "contents": ", ".join(parts) if parts else "config-only",
            }
        )
    return out


@router.get("/snapshots/{name}", tags=["snapshots"])
def get_snapshot_api(name: str) -> dict[str, Any]:
    try:
        return snapshot_show(name)
    except typer.Exit as exc:
        raise HTTPException(status_code=404, detail=f"Snapshot '{name}' not found") from exc


@router.post("/snapshots", response_model=OperationRecord, status_code=201, tags=["snapshots"])
def create_snapshot_api(req: SnapshotCreateRequest) -> OperationRecord:
    label = req.name or "auto"
    return _run_tracked(
        "snapshot",
        label,
        "create",
        lambda: snapshot_create(req.name, overwrite=req.overwrite),
    )


@router.post("/snapshots/{name}/restore", response_model=OperationRecord, tags=["snapshots"])
def restore_snapshot_api(name: str) -> OperationRecord:
    return _run_tracked(
        "snapshot",
        name,
        "restore",
        lambda: snapshot_restore(name),
    )


@router.delete("/snapshots/{name}", response_model=OperationRecord, tags=["snapshots"])
def delete_snapshot_api(name: str) -> OperationRecord:
    return _run_tracked(
        "snapshot",
        name,
        "delete",
        lambda: snapshot_delete(name),
    )


# --------------------------------------------------
# RAIOS Fiber API (/fiber — Multi-Laptop Federation)
# --------------------------------------------------


def _verify_fiber_bearer(authorization: str | None) -> None:
    expected = get_local_fiber_token()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="RAIOS Fiber is not initialized on this node (run 'raios fiber init').",
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Fiber Bearer token.",
        )
    provided = authorization[7:].strip()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid Fiber Bearer token.",
        )


@router.get("/fiber/identity", tags=["federation"])
def get_fiber_identity_api() -> dict[str, Any]:
    return local_fiber_identity()


@router.get("/fiber/status", tags=["federation"])
def get_fiber_status_api() -> dict[str, Any]:
    return fiber_status_data()


@router.post("/fiber/init", tags=["federation"])
def init_fiber_api(rotate: bool = False) -> dict[str, Any]:
    _invalidate_console_cache()
    return fiber_init(rotate_token=rotate)


@router.post("/fiber/peers", response_model=OperationRecord, status_code=201, tags=["federation"])
def add_fiber_peer_api(req: FiberPeerRequest) -> OperationRecord:
    return _run_tracked(
        "fiber-peer",
        req.region,
        "add",
        lambda: fiber_peer_add(req.region, req.url, token=req.token),
    )


@router.delete("/fiber/peers/{region}", response_model=OperationRecord, tags=["federation"])
def remove_fiber_peer_api(region: str) -> OperationRecord:
    return _run_tracked(
        "fiber-peer",
        region,
        "remove",
        lambda: fiber_peer_remove(region),
    )


# --------------------------------------------------
# Private Container Registry API (/registry — ECR/ACR)
# --------------------------------------------------


@router.get("/lakehouse", tags=["lakehouse"])
def get_lakehouse_api() -> dict[str, Any]:
    return lakehouse_status_data()


@router.post("/lakehouse/query", tags=["lakehouse"])
def run_lakehouse_query_api(req: LakehouseQueryRequest) -> dict[str, Any]:
    try:
        return lakehouse_query_data(req.sql, limit=req.limit)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/registry", tags=["storage"])
def get_registry_api() -> dict[str, Any]:
    return registry_status_data()


@router.post("/registry/enable", response_model=OperationRecord, status_code=201, tags=["storage"])
def enable_registry_api(port: int = REGISTRY_PORT) -> OperationRecord:
    return _run_tracked(
        "registry",
        "raios-registry",
        "enable",
        lambda: registry_enable(port=port, wait=False),
    )


@router.delete("/registry", response_model=OperationRecord, tags=["storage"])
def disable_registry_api(delete_data: bool = False) -> OperationRecord:
    return _run_tracked(
        "registry",
        "raios-registry",
        "disable",
        lambda: registry_disable(delete_data=delete_data),
    )


@router.post("/fiber/failover", response_model=OperationRecord, tags=["federation"])
def trigger_fiber_failover_api(req: FiberFailoverRequest) -> OperationRecord:
    return _run_tracked(
        "fiber-failover",
        f"{req.app_name}->{req.to_region}",
        "failover",
        lambda: fiber_failover(req.app_name, to_region=req.to_region),
    )


@router.post("/fiber/remote-deploy", response_model=OperationRecord, status_code=201, tags=["federation"])
def receive_fiber_remote_deploy_api(
    req: AppCreateRequest,
    authorization: str | None = Header(default=None),
) -> OperationRecord:
    _verify_fiber_bearer(authorization)
    return _run_tracked(
        "fiber-app",
        req.name,
        "remote-deploy",
        lambda: app_deploy(req.name, image=req.image, port=req.port, replicas=req.replicas, wait=False),
    )


@router.post("/fiber/remote-scale", response_model=OperationRecord, tags=["federation"])
def receive_fiber_remote_scale_api(
    req: FiberScaleRequest,
    authorization: str | None = Header(default=None),
) -> OperationRecord:
    _verify_fiber_bearer(authorization)
    return _run_tracked(
        "fiber-scale",
        req.name,
        f"scale-{req.replicas}",
        lambda: app_scale(req.name, replicas=req.replicas),
    )


@router.post("/fiber/receive-backup", response_model=OperationRecord, status_code=201, tags=["federation"])
def receive_fiber_backup_api(
    req: FiberReceiveBackupRequest,
    authorization: str | None = Header(default=None),
) -> OperationRecord:
    _verify_fiber_bearer(authorization)

    def _apply_remote_backup() -> None:
        raw_bytes = base64.b64decode(req.archive_b64.encode("ascii"))
        with tempfile.TemporaryDirectory() as tmp_dir:
            arc_path = Path(tmp_dir) / f"{req.snapshot_name}.tar.gz"
            arc_path.write_bytes(raw_bytes)
            snapshot_import(str(arc_path), name=req.snapshot_name, overwrite=True)
        if req.deploy_app:
            app_deploy(req.deploy_app, wait=False)
        if req.restore:
            snapshot_restore(req.snapshot_name)

    return _run_tracked(
        "fiber-backup",
        req.snapshot_name,
        "receive-restore",
        _apply_remote_backup,
    )


# --------------------------------------------------
# Operations API (/operations, /operations/{id})
# --------------------------------------------------


@router.get("/operations", response_model=list[OperationRecord], tags=["operations"])
def list_operations(limit: int = 50) -> list[OperationRecord]:
    with _ops_lock:
        records = sorted(_operations.values(), key=lambda r: r.updated_at, reverse=True)
        return records[:limit]


@router.get("/operations/{operation_id}", response_model=OperationRecord, tags=["operations"])
def get_operation(operation_id: str) -> OperationRecord:
    with _ops_lock:
        rec = _operations.get(operation_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Operation '{operation_id}' not found")
    return rec


# --------------------------------------------------
# Fast Cached Console Snapshot (/console/snapshot)
# --------------------------------------------------


def _safe_call(fn, default):
    try:
        return fn()
    except Exception:
        return default


@router.get("/console/snapshot", tags=["default"])
def get_console_snapshot(fresh: bool = False) -> dict[str, Any]:
    """
    Single consolidated payload for the Web Console with a 15-second in-memory
    TTL cache (invalidated automatically on any mutation or `?fresh=true`).
    Makes opening new Console tabs/windows near-instant (< 10ms).
    """
    now = time.monotonic()
    if not fresh:
        with _cache_lock:
            cached = _console_snapshot_cache.get("data")
            age = now - float(_console_snapshot_cache.get("ts") or 0.0)
            if cached is not None and age < CONSOLE_CACHE_TTL_SECONDS:
                return {**cached, "ops": [o.model_dump(mode="json") for o in list_operations()]}

    tasks: dict[str, tuple[Any, Any]] = {
        "overview": (platform_overview, {"region": {"name": "local-region"}, "runtime": {}, "kubernetes": {"ready": False, "nodes": []}}),
        "aws": (get_aws_status, {"state": "Unknown", "image": "-", "endpoint": "-"}),
        "mc": (get_multicloud_status, {"gcp": {"state": "Disabled"}, "azure": {"state": "Disabled"}}),
        "ai": (get_ai_status, {"state": "Unknown", "models": []}),
        "apps": (list_apps, []),
        "instances": (list_instances, []),
        "dbs": (list_databases, []),
        "docdbs": (list_docdbs, []),
        "queues": (list_queues, []),
        "jobs": (list_jobs, []),
        "fns": (list_functions, []),
        "storage": (list_storage, {"object_store": {"state": "Unknown", "buckets": []}, "volumes": []}),
        "snaps": (list_snapshots_api, []),
        "metrics": (get_live_metrics, {"enabled": False, "ready": False, "state": "Disabled", "nodes": [], "pods": [], "totals": {}, "history": []}),
        "ingress": (get_ingress_api, {"enabled": False, "ready": False, "state": "Disabled", "port": 8090, "routes": []}),
        "ztrust": (get_ztrust_audit_api, {"score": 0, "grade": "-", "landing_zone": {"environments": [], "ready": False}, "checks": []}),
        "iamUsers": (list_iam_users_api, []),
        "iamRoles": (list_iam_roles_api, []),
        "net": (get_vpc_security_groups_api, {"vpcs": [], "security_groups": []}),
        "fiber": (get_fiber_status_api, {"local": {}, "peers": []}),
        "registry": (get_registry_api, {"enabled": False, "ready": False, "state": "Disabled", "endpoint": "localhost:5000", "repositories": []}),
    }

    payload: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {k: pool.submit(_safe_call, fn, default) for k, (fn, default) in tasks.items()}
        for k, fut in futures.items():
            try:
                payload[k] = fut.result(timeout=25)
            except Exception:
                payload[k] = tasks[k][1]
    payload["ops"] = [o.model_dump(mode="json") for o in list_operations()]

    with _cache_lock:
        _console_snapshot_cache["ts"] = time.monotonic()
        _console_snapshot_cache["data"] = payload

    return payload
