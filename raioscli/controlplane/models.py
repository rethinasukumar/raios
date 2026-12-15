from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


# --------------------------------------------------
# Shared Types
# --------------------------------------------------

NodeRole = Literal[
    "controlplane",
    "dataplane",
]

NodeStatus = Literal[
    "pending",
    "starting",
    "running",
    "maintenance",
    "stopped",
    "failed",
]

RegionStatus = Literal[
    "pending",
    "starting",
    "running",
    "stopped",
    "failed",
]

WorkloadStatus = Literal[
    "pending",
    "scheduled",
    "running",
    "stopped",
    "failed",
]


# --------------------------------------------------
# Base Response Model
# --------------------------------------------------

class ResponseModel(BaseModel):
    """
    Base model for API responses.

    from_attributes=True allows Pydantic to create responses
    directly from ORM/database model instances.
    """

    model_config = ConfigDict(from_attributes=True)


# --------------------------------------------------
# Region Models
# --------------------------------------------------

class Region(BaseModel):
    name: str
    provider: str
    status: RegionStatus = "pending"


class RegionResponse(ResponseModel):
    name: str
    provider: str
    status: RegionStatus


# --------------------------------------------------
# Node Models
# --------------------------------------------------

class Node(BaseModel):
    """
    Internal node representation.
    """

    name: str
    role: NodeRole
    status: NodeStatus = "pending"


class NodeResponse(ResponseModel):
    """
    Node representation returned by the API.
    """

    id: int = Field(ge=1)
    name: str
    role: NodeRole
    ip_address: str | None = None
    status: NodeStatus
    region: str


# --------------------------------------------------
# Workload Models
# --------------------------------------------------

class Workload(BaseModel):
    """
    Internal workload representation.
    """

    name: str
    image: str
    status: WorkloadStatus = "pending"
    node: str | None = None


class WorkloadCreate(BaseModel):
    """
    Request body used to create a workload.

    If node is None, the scheduler selects an eligible node.
    """

    name: str = Field(min_length=1)
    image: str = Field(min_length=1)
    node: str | None = None


class WorkloadResponse(ResponseModel):
    """
    Workload representation returned by the API.
    """

    id: int = Field(ge=1)
    name: str
    image: str
    status: WorkloadStatus
    node: str | None = None


class WorkloadMoveRequest(BaseModel):
    """
    Request body used to move or reschedule a workload.

    If node is None, the scheduler selects a new node.
    """

    node: str | None = None


# --------------------------------------------------
# Scheduler and Placement Models
# --------------------------------------------------

class PlacementResponse(BaseModel):
    """
    Result of a scheduler placement operation.
    """

    workload: WorkloadResponse
    previous_node: str | None = None
    selected_node: str
    reason: str


class SchedulerSummary(BaseModel):
    """
    Current scheduler state and workload distribution.
    """

    strategy: str
    eligible_nodes: list[str] = Field(default_factory=list)
    workload_distribution: dict[str, int] = Field(
        default_factory=dict
    )


# --------------------------------------------------
# Cluster Models
# --------------------------------------------------

class ClusterSummary(BaseModel):
    region: str
    node_count: int = Field(ge=0)
    running_nodes: int = Field(ge=0)
    workload_count: int = Field(ge=0)


# --------------------------------------------------
# General API Models
# --------------------------------------------------

class MessageResponse(BaseModel):
    message: str