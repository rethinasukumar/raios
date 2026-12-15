from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .models import (
    ClusterSummary,
    MessageResponse,
    Node,
    Region,
    Workload,
)
from .platform_router import router as platform_router


# --------------------------------------------------
# Application
# --------------------------------------------------

app = FastAPI(
    title="RAIOS Control Plane",
    description=(
        "Control-plane API for managing the RAIOS region, "
        "nodes, workloads, applications, databases, queues, "
        "storage, functions, and AWS compatibility."
    ),
    version="0.3.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

app.include_router(platform_router)


@app.get("/console", response_class=HTMLResponse, tags=["console"])
def console_ui() -> HTMLResponse:
    html_path = Path(__file__).resolve().parent / "console.html"
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))


# --------------------------------------------------
# Type aliases
# --------------------------------------------------

WorkloadLifecycleStatus = Literal[
    "pending",
    "scheduled",
    "running",
    "stopped",
    "failed",
]

NodeLifecycleStatus = Literal[
    "running",
    "stopped",
    "maintenance",
    "failed",
]

PlacementAction = Literal[
    "created",
    "moved",
    "rescheduled",
]

SchedulerStrategy = Literal[
    "least-loaded",
]


# --------------------------------------------------
# API-only request/response models
# --------------------------------------------------

class HealthResponse(BaseModel):
    status: str
    service: str
    version: str


class WorkloadStatusUpdate(BaseModel):
    status: WorkloadLifecycleStatus


class NodeStatusUpdate(BaseModel):
    status: NodeLifecycleStatus


class WorkloadMoveRequest(BaseModel):
    node: str | None = Field(
        default=None,
        description=(
            "Destination dataplane node. When omitted, "
            "the scheduler selects another eligible node."
        ),
    )


class PlacementResponse(BaseModel):
    workload: Workload
    previous_node: str | None = None
    selected_node: str
    reason: str
    strategy: str
    placement_id: str


class PlacementRecord(BaseModel):
    id: str
    workload: str
    action: PlacementAction
    previous_node: str | None = None
    selected_node: str
    strategy: str
    reason: str
    created_at: datetime


class NodeSchedulingDetail(BaseModel):
    node: str
    eligible: bool
    workload_count: int
    reason: str


class SchedulingPreview(BaseModel):
    strategy: str
    excluded_node: str | None = None
    selected_node: str
    reason: str
    candidates: list[NodeSchedulingDetail]


class SchedulerSummary(BaseModel):
    strategy: str
    eligible_nodes: list[str]
    workload_distribution: dict[str, int]
    total_eligible_nodes: int
    total_scheduled_workloads: int


class WorkloadPlacementSummary(BaseModel):
    workload: str
    node: str | None
    status: str | None
    node_eligible: bool
    node_status: str | None


class PlacementVisibilityResponse(BaseModel):
    placements: list[WorkloadPlacementSummary]
    workload_distribution: dict[str, int]
    unassigned_workloads: list[str]


# --------------------------------------------------
# Temporary in-memory state
# --------------------------------------------------

state_lock = RLock()

region = Region(
    name="ap-sg-1",
    provider="docker-desktop",
    status="running",
)

nodes: list[Node] = [
    Node(
        name="cp-1",
        role="controlplane",
        status="running",
    ),
    Node(
        name="dp-1",
        role="dataplane",
        status="running",
    ),
    Node(
        name="dp-2",
        role="dataplane",
        status="running",
    ),
    Node(
        name="dp-3",
        role="dataplane",
        status="running",
    ),
]

workloads: list[Workload] = []

placement_history: list[PlacementRecord] = []


def reset_state() -> None:
    """Reset in-memory control-plane state to defaults (useful for tests)."""
    with state_lock:
        nodes[:] = [
            Node(name="cp-1", role="controlplane", status="running"),
            Node(name="dp-1", role="dataplane", status="running"),
            Node(name="dp-2", role="dataplane", status="running"),
            Node(name="dp-3", role="dataplane", status="running"),
        ]
        workloads.clear()
        placement_history.clear()


# --------------------------------------------------
# Generic model helpers
# --------------------------------------------------

def utc_now() -> datetime:
    """
    Return a timezone-aware UTC timestamp.
    """

    return datetime.now(timezone.utc)


def model_to_dict(model: BaseModel) -> dict[str, Any]:
    """
    Support both Pydantic v1 and Pydantic v2.
    """

    if hasattr(model, "model_dump"):
        return model.model_dump()

    return model.dict()


def copy_model(
    model: BaseModel,
    **changes: Any,
) -> Any:
    """
    Return a copy of a Pydantic model with selected
    fields changed.

    Supports both Pydantic v1 and Pydantic v2.
    """

    if hasattr(model, "model_copy"):
        return model.model_copy(
            update=changes,
        )

    return model.copy(
        update=changes,
    )


def replace_node(
    original: Node,
    replacement: Node,
) -> Node:
    """
    Replace a node in the in-memory collection.
    """

    index = nodes.index(original)
    nodes[index] = replacement
    return replacement


def replace_workload(
    original: Workload,
    replacement: Workload,
) -> Workload:
    """
    Replace a workload in the in-memory collection.
    """

    index = workloads.index(original)
    workloads[index] = replacement
    return replacement


# --------------------------------------------------
# Lookup helpers
# --------------------------------------------------

def find_node(name: str) -> Node:
    for node in nodes:
        if node.name == name:
            return node

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Node '{name}' not found",
    )


def find_workload(name: str) -> Workload:
    for workload in workloads:
        if workload.name == name:
            return workload

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Workload '{name}' not found",
    )


def remove_workload(name: str) -> Workload:
    with state_lock:
        workload = find_workload(name)
        workloads.remove(workload)
        return workload


# --------------------------------------------------
# Node eligibility helpers
# --------------------------------------------------

def is_dataplane(node: Node) -> bool:
    return node.role == "dataplane"


def is_running(node: Node) -> bool:
    return node.status == "running"


def is_node_eligible(node: Node) -> bool:
    return is_dataplane(node) and is_running(node)


def eligible_dataplane_nodes(
    excluded_node: str | None = None,
) -> list[Node]:
    """
    Return running dataplane nodes that can receive workloads.
    """

    return [
        node
        for node in nodes
        if (
            is_node_eligible(node)
            and node.name != excluded_node
        )
    ]


def validate_dataplane_node(name: str) -> Node:
    """
    Validate that a node exists, is a dataplane, and is running.
    """

    node = find_node(name)

    if not is_dataplane(node):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Node '{name}' cannot host workloads because "
                f"its role is '{node.role}'"
            ),
        )

    if not is_running(node):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Node '{name}' cannot host workloads because "
                f"its status is '{node.status}'"
            ),
        )

    return node


def ensure_node_can_be_disabled(node: Node) -> None:
    """
    Prevent a dataplane from being made unavailable while it
    still hosts workloads.
    """

    if not is_dataplane(node):
        return

    assigned_workloads = [
        workload.name
        for workload in workloads
        if workload.node == node.name
    ]

    if assigned_workloads:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": (
                    f"Node '{node.name}' still hosts workloads"
                ),
                "workloads": assigned_workloads,
                "suggestion": (
                    "Move or reschedule the workloads before "
                    "changing the node status"
                ),
            },
        )


# --------------------------------------------------
# Workload lifecycle helpers
# --------------------------------------------------

def workload_status_value(
    workload: Workload,
) -> str | None:
    return getattr(
        workload,
        "status",
        None,
    )


def workload_is_assigned(
    workload: Workload,
) -> bool:
    return bool(
        getattr(
            workload,
            "node",
            None,
        )
    )


def workload_counts_toward_load(
    workload: Workload,
) -> bool:
    """
    Determine whether a workload counts toward scheduler load.

    Stopped and failed workloads remain visible but do not
    contribute to active scheduler load.
    """

    workload_status = workload_status_value(workload)

    return (
        workload_is_assigned(workload)
        and workload_status not in {
            "stopped",
            "failed",
        }
    )


def validate_workload_status_transition(
    current_status: str | None,
    requested_status: str,
) -> None:
    """
    Validate basic Phase 3 workload lifecycle transitions.
    """

    if current_status is None:
        return

    allowed_transitions: dict[str, set[str]] = {
        "pending": {
            "scheduled",
            "failed",
        },
        "scheduled": {
            "running",
            "stopped",
            "failed",
        },
        "running": {
            "stopped",
            "failed",
        },
        "stopped": {
            "scheduled",
            "running",
        },
        "failed": {
            "pending",
            "scheduled",
        },
    }

    if requested_status == current_status:
        return

    allowed = allowed_transitions.get(
        current_status,
        set(),
    )

    if requested_status not in allowed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Invalid workload status transition from "
                f"'{current_status}' to '{requested_status}'"
            ),
        )


# --------------------------------------------------
# Scheduler load helpers
# --------------------------------------------------

def workload_count_for_node(
    node_name: str,
) -> int:
    """
    Count active workloads assigned to a node.
    """

    return sum(
        1
        for workload in workloads
        if (
            workload.node == node_name
            and workload_counts_toward_load(workload)
        )
    )


def workload_distribution() -> dict[str, int]:
    """
    Return active workload counts for all dataplane nodes.
    """

    return {
        node.name: workload_count_for_node(node.name)
        for node in nodes
        if is_dataplane(node)
    }


def total_scheduled_workloads() -> int:
    return sum(
        1
        for workload in workloads
        if workload_counts_toward_load(workload)
    )


def node_scheduling_details(
    excluded_node: str | None = None,
) -> list[NodeSchedulingDetail]:
    """
    Return placement eligibility and load for each dataplane node.
    """

    details: list[NodeSchedulingDetail] = []

    for node in sorted(
        (
            item
            for item in nodes
            if is_dataplane(item)
        ),
        key=lambda item: item.name,
    ):
        if node.name == excluded_node:
            detail = NodeSchedulingDetail(
                node=node.name,
                eligible=False,
                workload_count=workload_count_for_node(
                    node.name,
                ),
                reason="excluded current node",
            )
        elif not is_running(node):
            detail = NodeSchedulingDetail(
                node=node.name,
                eligible=False,
                workload_count=workload_count_for_node(
                    node.name,
                ),
                reason=(
                    f"node status is '{node.status}'"
                ),
            )
        else:
            detail = NodeSchedulingDetail(
                node=node.name,
                eligible=True,
                workload_count=workload_count_for_node(
                    node.name,
                ),
                reason="running dataplane",
            )

        details.append(detail)

    return details


def select_dataplane_node(
    excluded_node: str | None = None,
) -> Node:
    """
    Select the least-loaded running dataplane node.

    Ties are resolved predictably by node name.
    """

    candidates = eligible_dataplane_nodes(
        excluded_node=excluded_node,
    )

    if not candidates:
        if excluded_node is not None:
            raise HTTPException(
                status_code=(
                    status.HTTP_503_SERVICE_UNAVAILABLE
                ),
                detail=(
                    "No alternative running dataplane node "
                    "is available"
                ),
            )

        raise HTTPException(
            status_code=(
                status.HTTP_503_SERVICE_UNAVAILABLE
            ),
            detail=(
                "No running dataplane node is available"
            ),
        )

    return min(
        candidates,
        key=lambda candidate: (
            workload_count_for_node(candidate.name),
            candidate.name,
        ),
    )


def preview_scheduling(
    excluded_node: str | None = None,
) -> SchedulingPreview:
    """
    Preview the scheduler decision without modifying state.
    """

    selected_node = select_dataplane_node(
        excluded_node=excluded_node,
    )

    return SchedulingPreview(
        strategy="least-loaded",
        excluded_node=excluded_node,
        selected_node=selected_node.name,
        reason=(
            "Selected the running dataplane with the "
            "lowest active workload count. Ties are "
            "resolved by node name."
        ),
        candidates=node_scheduling_details(
            excluded_node=excluded_node,
        ),
    )


# --------------------------------------------------
# Placement helpers
# --------------------------------------------------

def create_placement_record(
    workload: Workload,
    action: PlacementAction,
    previous_node: str | None,
    selected_node: str,
    reason: str,
) -> PlacementRecord:
    """
    Record a scheduler decision for placement visibility.
    """

    record = PlacementRecord(
        id=str(uuid4()),
        workload=workload.name,
        action=action,
        previous_node=previous_node,
        selected_node=selected_node,
        strategy="least-loaded",
        reason=reason,
        created_at=utc_now(),
    )

    placement_history.append(record)
    return record


def place_workload(
    workload: Workload,
    requested_node: str | None = None,
    excluded_node: str | None = None,
) -> tuple[Workload, Node, str]:
    """
    Place a workload on a requested node or automatically
    select the least-loaded running dataplane node.
    """

    if requested_node is not None:
        selected_node = validate_dataplane_node(
            requested_node,
        )
        reason = "requested node"
    else:
        selected_node = select_dataplane_node(
            excluded_node=excluded_node,
        )
        reason = (
            "least-loaded running dataplane; "
            "ties resolved by node name"
        )

    changes: dict[str, Any] = {
        "node": selected_node.name,
    }

    workload_data = model_to_dict(workload)

    if "status" in workload_data:
        changes["status"] = "scheduled"

    placed_workload = copy_model(
        workload,
        **changes,
    )

    return (
        placed_workload,
        selected_node,
        reason,
    )


def placement_response(
    workload: Workload,
    previous_node: str | None,
    selected_node: Node,
    reason: str,
    record: PlacementRecord,
) -> PlacementResponse:
    return PlacementResponse(
        workload=workload,
        previous_node=previous_node,
        selected_node=selected_node.name,
        reason=reason,
        strategy="least-loaded",
        placement_id=record.id,
    )


# --------------------------------------------------
# Root API
# --------------------------------------------------

@app.get(
    "/",
    response_model=MessageResponse,
    tags=["default"],
)
def root() -> MessageResponse:
    return MessageResponse(
        message=(
            "RAIOS Control Plane is running. "
            "Open /docs for the interactive API."
        ),
    )


# --------------------------------------------------
# Health API
# --------------------------------------------------

@app.get(
    "/health",
    response_model=HealthResponse,
    tags=["default"],
)
def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service="raios-control-plane",
        version=app.version,
    )


@app.get(
    "/health/ready",
    response_model=HealthResponse,
    tags=["default"],
)
def readiness() -> HealthResponse:
    with state_lock:
        running_controlplanes = [
            node
            for node in nodes
            if (
                node.role == "controlplane"
                and node.status == "running"
            )
        ]

        running_dataplanes = (
            eligible_dataplane_nodes()
        )

        if not running_controlplanes:
            raise HTTPException(
                status_code=(
                    status.HTTP_503_SERVICE_UNAVAILABLE
                ),
                detail=(
                    "No running control-plane node "
                    "is available"
                ),
            )

        if not running_dataplanes:
            raise HTTPException(
                status_code=(
                    status.HTTP_503_SERVICE_UNAVAILABLE
                ),
                detail=(
                    "No running dataplane node "
                    "is available"
                ),
            )

        return HealthResponse(
            status="ready",
            service="raios-control-plane",
            version=app.version,
        )


# --------------------------------------------------
# Region API
# --------------------------------------------------

@app.get(
    "/region",
    response_model=Region,
    tags=["region"],
)
def get_region() -> Region:
    with state_lock:
        return region


# --------------------------------------------------
# Node API
# --------------------------------------------------

@app.get(
    "/nodes",
    response_model=list[Node],
    tags=["nodes"],
)
def list_nodes(
    role: str | None = Query(
        default=None,
        description="Filter nodes by role",
    ),
    node_status: str | None = Query(
        default=None,
        alias="status",
        description="Filter nodes by status",
    ),
    eligible: bool | None = Query(
        default=None,
        description=(
            "Filter nodes by workload scheduling eligibility"
        ),
    ),
) -> list[Node]:
    with state_lock:
        result = list(nodes)

        if role is not None:
            result = [
                node
                for node in result
                if node.role == role
            ]

        if node_status is not None:
            result = [
                node
                for node in result
                if node.status == node_status
            ]

        if eligible is not None:
            result = [
                node
                for node in result
                if is_node_eligible(node) == eligible
            ]

        return result


@app.get(
    "/nodes/{name}",
    response_model=Node,
    tags=["nodes"],
)
def get_node(name: str) -> Node:
    with state_lock:
        return find_node(name)


@app.patch(
    "/nodes/{name}/status",
    response_model=Node,
    tags=["nodes"],
)
def update_node_status(
    name: str,
    update: NodeStatusUpdate,
) -> Node:
    """
    Update node availability.

    A dataplane cannot be stopped, failed, or placed into
    maintenance while it still hosts workloads.
    """

    with state_lock:
        node = find_node(name)

        if (
            update.status != "running"
            and node.status == "running"
        ):
            ensure_node_can_be_disabled(node)

        updated_node = copy_model(
            node,
            status=update.status,
        )

        return replace_node(
            node,
            updated_node,
        )


@app.get(
    "/nodes/{name}/workloads",
    response_model=list[Workload],
    tags=["nodes"],
)
def list_node_workloads(
    name: str,
) -> list[Workload]:
    with state_lock:
        find_node(name)

        return [
            workload
            for workload in workloads
            if workload.node == name
        ]


# --------------------------------------------------
# Workload API
# --------------------------------------------------

@app.get(
    "/workloads",
    response_model=list[Workload],
    tags=["workloads"],
)
def list_workloads(
    node: str | None = Query(
        default=None,
        description="Filter workloads by assigned node",
    ),
    workload_status: str | None = Query(
        default=None,
        alias="status",
        description="Filter workloads by lifecycle status",
    ),
) -> list[Workload]:
    with state_lock:
        result = list(workloads)

        if node is not None:
            find_node(node)

            result = [
                workload
                for workload in result
                if workload.node == node
            ]

        if workload_status is not None:
            result = [
                workload
                for workload in result
                if workload_status_value(workload)
                == workload_status
            ]

        return result


@app.get(
    "/workloads/{name}",
    response_model=Workload,
    tags=["workloads"],
)
def get_workload(name: str) -> Workload:
    with state_lock:
        return find_workload(name)


@app.post(
    "/workloads",
    response_model=PlacementResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["workloads"],
)
def create_workload(
    workload: Workload,
) -> PlacementResponse:
    """
    Create and place a workload.

    If no node is supplied, the scheduler assigns the workload
    to the least-loaded running dataplane node.
    """

    with state_lock:
        if any(
            existing.name == workload.name
            for existing in workloads
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Workload '{workload.name}' "
                    "already exists"
                ),
            )

        requested_node = workload.node

        placed_workload, selected_node, reason = (
            place_workload(
                workload=workload,
                requested_node=requested_node,
            )
        )

        workloads.append(placed_workload)

        record = create_placement_record(
            workload=placed_workload,
            action="created",
            previous_node=None,
            selected_node=selected_node.name,
            reason=reason,
        )

        return placement_response(
            workload=placed_workload,
            previous_node=None,
            selected_node=selected_node,
            reason=reason,
            record=record,
        )


@app.patch(
    "/workloads/{name}/status",
    response_model=Workload,
    tags=["workloads"],
)
def update_workload_status(
    name: str,
    update: WorkloadStatusUpdate,
) -> Workload:
    """
    Update the lifecycle status of an existing workload.
    """

    with state_lock:
        workload = find_workload(name)
        workload_data = model_to_dict(workload)

        if "status" not in workload_data:
            raise HTTPException(
                status_code=(
                    status.HTTP_501_NOT_IMPLEMENTED
                ),
                detail=(
                    "The Workload model does not define "
                    "a status field"
                ),
            )

        current_status = workload_status_value(
            workload,
        )

        validate_workload_status_transition(
            current_status=current_status,
            requested_status=update.status,
        )

        updated_workload = copy_model(
            workload,
            status=update.status,
        )

        return replace_workload(
            workload,
            updated_workload,
        )


@app.post(
    "/workloads/{name}/move",
    response_model=PlacementResponse,
    tags=["workloads"],
)
def move_workload(
    name: str,
    request: WorkloadMoveRequest,
) -> PlacementResponse:
    """
    Move a workload to a requested node or automatically
    move it to another eligible dataplane node.
    """

    with state_lock:
        workload = find_workload(name)
        previous_node = workload.node

        if (
            request.node is not None
            and request.node == previous_node
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Workload '{name}' is already assigned "
                    f"to node '{request.node}'"
                ),
            )

        placed_workload, selected_node, reason = (
            place_workload(
                workload=workload,
                requested_node=request.node,
                excluded_node=(
                    previous_node
                    if request.node is None
                    else None
                ),
            )
        )

        replace_workload(
            workload,
            placed_workload,
        )

        record = create_placement_record(
            workload=placed_workload,
            action="moved",
            previous_node=previous_node,
            selected_node=selected_node.name,
            reason=reason,
        )

        return placement_response(
            workload=placed_workload,
            previous_node=previous_node,
            selected_node=selected_node,
            reason=reason,
            record=record,
        )


@app.delete(
    "/workloads/{name}",
    response_model=Workload,
    tags=["workloads"],
)
def delete_workload(name: str) -> Workload:
    return remove_workload(name)


# --------------------------------------------------
# Scheduler API
# --------------------------------------------------

@app.get(
    "/scheduler/summary",
    response_model=SchedulerSummary,
    tags=["scheduler"],
)
def scheduler_summary() -> SchedulerSummary:
    with state_lock:
        eligible_nodes = eligible_dataplane_nodes()

        return SchedulerSummary(
            strategy="least-loaded",
            eligible_nodes=[
                node.name
                for node in eligible_nodes
            ],
            workload_distribution=(
                workload_distribution()
            ),
            total_eligible_nodes=len(
                eligible_nodes,
            ),
            total_scheduled_workloads=(
                total_scheduled_workloads()
            ),
        )


@app.get(
    "/scheduler/preview",
    response_model=SchedulingPreview,
    tags=["scheduler"],
)
def scheduler_preview(
    excluded_node: str | None = Query(
        default=None,
        description=(
            "Optional node to exclude from the scheduling "
            "decision"
        ),
    ),
) -> SchedulingPreview:
    """
    Preview the next automatic scheduling decision without
    creating or moving a workload.
    """

    with state_lock:
        if excluded_node is not None:
            find_node(excluded_node)

        return preview_scheduling(
            excluded_node=excluded_node,
        )


@app.get(
    "/scheduler/placements",
    response_model=PlacementVisibilityResponse,
    tags=["scheduler"],
)
def scheduler_placements() -> PlacementVisibilityResponse:
    """
    Show the current placement of every workload.
    """

    with state_lock:
        placements: list[
            WorkloadPlacementSummary
        ] = []

        unassigned_workloads: list[str] = []

        for workload in sorted(
            workloads,
            key=lambda item: item.name,
        ):
            assigned_node_name = getattr(
                workload,
                "node",
                None,
            )

            assigned_node: Node | None = None

            if assigned_node_name is not None:
                assigned_node = next(
                    (
                        node
                        for node in nodes
                        if node.name
                        == assigned_node_name
                    ),
                    None,
                )
            else:
                unassigned_workloads.append(
                    workload.name,
                )

            placements.append(
                WorkloadPlacementSummary(
                    workload=workload.name,
                    node=assigned_node_name,
                    status=workload_status_value(
                        workload,
                    ),
                    node_eligible=(
                        assigned_node is not None
                        and is_node_eligible(
                            assigned_node,
                        )
                    ),
                    node_status=(
                        assigned_node.status
                        if assigned_node is not None
                        else None
                    ),
                )
            )

        return PlacementVisibilityResponse(
            placements=placements,
            workload_distribution=(
                workload_distribution()
            ),
            unassigned_workloads=(
                unassigned_workloads
            ),
        )


@app.get(
    "/scheduler/history",
    response_model=list[PlacementRecord],
    tags=["scheduler"],
)
def scheduler_history(
    workload: str | None = Query(
        default=None,
        description=(
            "Filter placement history by workload name"
        ),
    ),
    node: str | None = Query(
        default=None,
        description=(
            "Filter placement history by selected node"
        ),
    ),
    limit: int = Query(
        default=100,
        ge=1,
        le=500,
        description=(
            "Maximum number of placement records to return"
        ),
    ),
) -> list[PlacementRecord]:
    """
    Return scheduler placement decisions, newest first.
    """

    with state_lock:
        result = list(placement_history)

        if workload is not None:
            result = [
                record
                for record in result
                if record.workload == workload
            ]

        if node is not None:
            find_node(node)

            result = [
                record
                for record in result
                if record.selected_node == node
            ]

        result.sort(
            key=lambda record: record.created_at,
            reverse=True,
        )

        return result[:limit]


@app.post(
    "/scheduler/workloads/{name}/reschedule",
    response_model=PlacementResponse,
    tags=["scheduler"],
)
def reschedule_workload(
    name: str,
) -> PlacementResponse:
    """
    Automatically move a workload away from its current node.
    """

    with state_lock:
        workload = find_workload(name)
        previous_node = workload.node

        if previous_node is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Workload '{name}' is not currently "
                    "assigned to a node"
                ),
            )

        placed_workload, selected_node, reason = (
            place_workload(
                workload=workload,
                excluded_node=previous_node,
            )
        )

        replace_workload(
            workload,
            placed_workload,
        )

        record = create_placement_record(
            workload=placed_workload,
            action="rescheduled",
            previous_node=previous_node,
            selected_node=selected_node.name,
            reason=reason,
        )

        return placement_response(
            workload=placed_workload,
            previous_node=previous_node,
            selected_node=selected_node,
            reason=reason,
            record=record,
        )


# --------------------------------------------------
# Cluster API
# --------------------------------------------------

@app.get(
    "/cluster/summary",
    response_model=ClusterSummary,
    tags=["cluster"],
)
def cluster_summary() -> ClusterSummary:
    with state_lock:
        return ClusterSummary(
            region=region.name,
            node_count=len(nodes),
            running_nodes=sum(
                1
                for node in nodes
                if node.status == "running"
            ),
            workload_count=len(workloads),
        )