from typing import Callable

from raioscli.control.region import load_region_config
from raioscli.runtime.base import RuntimeProvider
from raioscli.runtime.kubernetes import KubernetesRuntime


_REGISTRY: dict[str, Callable[[], RuntimeProvider]] = {
    "docker-desktop": KubernetesRuntime,
    "kubernetes": KubernetesRuntime,
}


def register_runtime(name: str, factory: Callable[[], RuntimeProvider]) -> None:
    """Register a custom RAIOS RuntimeProvider backend."""
    _REGISTRY[name.lower()] = factory


def list_runtimes() -> list[str]:
    return sorted(_REGISTRY.keys())


def get_runtime(provider: str | None = None) -> RuntimeProvider:
    """
    Resolve the active RuntimeProvider from an explicit name or region.yaml.
    """
    selected = (provider or load_region_config(required=False)["region"]["provider"]).lower()
    factory = _REGISTRY.get(selected)
    if not factory:
        available = ", ".join(list_runtimes())
        raise ValueError(f"Unknown RAIOS runtime provider '{selected}' (available: {available})")
    return factory()
