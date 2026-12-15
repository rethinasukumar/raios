import json
from typing import Any

from raioscli.control.app import app_delete, app_deploy
from raioscli.control.db import (
    POSTGRES_PORT,
    POSTGRES_USER,
    db_create,
    db_delete,
    resource_name as db_resource_name,
)
from raioscli.control.queue import queue_create, queue_delete
from raioscli.control.region import get_kube_namespaces
from raioscli.control.storage import storage_create, storage_delete
from raioscli.providers import kubernetes as k8s
from raioscli.runtime.base import DatabaseRecord, RuntimeProvider


def _parse_storage_gb(size_str: str) -> int:
    digits = "".join(ch for ch in size_str if ch.isdigit())
    try:
        return max(1, int(digits)) if digits else 1
    except ValueError:
        return 1


class KubernetesRuntime(RuntimeProvider):
    """
    Docker Desktop Kubernetes implementation of RAIOS RuntimeProvider.
    """

    name = "docker-desktop"

    def create_database(
        self,
        name: str,
        *,
        size: str = "1Gi",
        wait: bool = True,
    ) -> DatabaseRecord:
        db_create(name, size=size, wait=wait)
        _, _, workloads_ns = get_kube_namespaces()
        res_name = db_resource_name(name)
        return DatabaseRecord(
            name=name,
            engine="postgres",
            status="available" if wait else "creating",
            host=f"{res_name}.{workloads_ns}.svc.cluster.local",
            port=POSTGRES_PORT,
            username=POSTGRES_USER,
            storage_gb=_parse_storage_gb(size),
        )

    def list_databases(self) -> list[DatabaseRecord]:
        context, _, workloads_ns = get_kube_namespaces()
        res = k8s.run_kubectl(
            "get",
            "statefulsets",
            "-n",
            workloads_ns,
            "-l",
            "raios.io/resource-type=database",
            "-o",
            "json",
            context=context,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []
        try:
            items = json.loads(res.stdout).get("items") or []
        except json.JSONDecodeError:
            return []

        records: list[DatabaseRecord] = []
        for item in items:
            meta = item.get("metadata") or {}
            labels = meta.get("labels") or {}
            spec = item.get("spec") or {}
            st = item.get("status") or {}

            res_name = meta.get("name", "")
            db_name = labels.get("raios.io/database") or res_name.removeprefix("raios-db-")
            desired = spec.get("replicas", 1)
            ready = st.get("readyReplicas", 0)
            status_str = "available" if ready >= desired and desired > 0 else "creating"

            storage_size = "1Gi"
            vcts = spec.get("volumeClaimTemplates") or []
            if vcts:
                storage_size = (
                    ((vcts[0].get("spec") or {}).get("resources") or {})
                    .get("requests", {})
                    .get("storage", "1Gi")
                )

            records.append(
                DatabaseRecord(
                    name=db_name,
                    engine="postgres",
                    status=status_str,
                    host=f"{res_name}.{workloads_ns}.svc.cluster.local",
                    port=POSTGRES_PORT,
                    username=POSTGRES_USER,
                    storage_gb=_parse_storage_gb(storage_size),
                )
            )
        return records

    def delete_database(self, name: str, *, delete_data: bool = False) -> None:
        db_delete(name, delete_data=delete_data)

    def create_queue(
        self,
        name: str,
        *,
        persist: bool = True,
        size: str = "512Mi",
        wait: bool = True,
    ) -> None:
        queue_create(name, persist=persist, size=size, wait=wait)

    def delete_queue(self, name: str, *, delete_data: bool = False) -> None:
        queue_delete(name, delete_data=delete_data)

    def create_bucket(self, bucket: str, *, wait: bool = True) -> None:
        storage_create(bucket, wait=wait)

    def delete_bucket(self, bucket: str, *, force: bool = False) -> None:
        storage_delete(bucket, force=force)

    def deploy_app(self, name: str, *, wait: bool = True) -> None:
        app_deploy(name, wait=wait)

    def delete_app(self, name: str) -> None:
        app_delete(name)

    def info(self) -> dict[str, Any]:
        context, system_ns, workloads_ns = get_kube_namespaces()
        return {
            "provider": self.name,
            "context": context,
            "system_namespace": system_ns,
            "workloads_namespace": workloads_ns,
        }
