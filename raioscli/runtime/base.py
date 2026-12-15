from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DatabaseRecord:
    name: str
    engine: str
    status: str
    host: str
    port: int
    username: str
    storage_gb: int = 1


class RuntimeProvider(ABC):
    """
    Pluggable runtime contract implemented by RAIOS execution backends
    (Kubernetes today; Hyper-V, AWS, GCP, Azure in future phases).
    """

    name: str = "base"

    # -- Databases --
    @abstractmethod
    def create_database(
        self,
        name: str,
        *,
        size: str = "1Gi",
        wait: bool = True,
    ) -> DatabaseRecord:
        raise NotImplementedError

    @abstractmethod
    def list_databases(self) -> list[DatabaseRecord]:
        raise NotImplementedError

    @abstractmethod
    def delete_database(
        self,
        name: str,
        *,
        delete_data: bool = False,
    ) -> None:
        raise NotImplementedError

    # -- Queues --
    @abstractmethod
    def create_queue(
        self,
        name: str,
        *,
        persist: bool = True,
        size: str = "512Mi",
        wait: bool = True,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    def delete_queue(self, name: str, *, delete_data: bool = False) -> None:
        raise NotImplementedError

    # -- Storage --
    @abstractmethod
    def create_bucket(self, bucket: str, *, wait: bool = True) -> None:
        raise NotImplementedError

    @abstractmethod
    def delete_bucket(self, bucket: str, *, force: bool = False) -> None:
        raise NotImplementedError

    # -- Applications --
    @abstractmethod
    def deploy_app(self, name: str, *, wait: bool = True) -> None:
        raise NotImplementedError

    @abstractmethod
    def delete_app(self, name: str) -> None:
        raise NotImplementedError

    # -- Info --
    def info(self) -> dict[str, Any]:
        return {"provider": self.name}
