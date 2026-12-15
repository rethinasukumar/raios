from typing import Optional
import typer

from raioscli.control.region import get_kube_target
from raioscli.providers.kubernetes import (
    describe_node,
    get_node_status,
    list_nodes,
)


def _print_result(result, title: str) -> None:
    if result.stdout:
        print()
        print(title)
        print("-" * 50)
        print(result.stdout.strip())

    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        raise typer.Exit(code=1)


def node_list() -> None:
    context, _ = get_kube_target()
    _print_result(list_nodes(context=context), "RAIOS NODES")


def node_show(name: str) -> None:
    context, _ = get_kube_target()
    _print_result(describe_node(name, context=context), f"RAIOS NODE ({name})")


def node_status(name: Optional[str] = None) -> None:
    context, _ = get_kube_target()
    title = f"RAIOS NODE STATUS ({name})" if name else "RAIOS NODE STATUS"
    _print_result(get_node_status(name, context=context), title)
