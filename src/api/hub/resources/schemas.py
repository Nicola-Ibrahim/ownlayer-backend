"""Infrastructure resource and lifecycle HTTP models."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from api.core.schemas import Contract

Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9._-]{0,63}$")]


class DesiredState(StrEnum):
    RUNNING = "running"
    DELETED = "deleted"


class ResourceStatus(StrEnum):
    PENDING = "pending"
    PROVISIONING = "provisioning"
    READY = "ready"
    FAILED = "failed"
    DELETING = "deleting"
    CLEANUP_FAILED = "cleanup_failed"
    DELETED = "deleted"


class ResourceRequest(Contract):
    environment_id: UUID
    version: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,49}$")]
    display_name: Annotated[str, Field(min_length=1, max_length=100)]
    template_id: Identifier
    target_id: Identifier
    size_id: Identifier
    ttl_seconds: Annotated[int, Field(strict=True, ge=1, le=86400)] = 3600


class RenewRequest(Contract):
    expected_revision: Annotated[int, Field(strict=True, ge=1)]
    expires_at: AwareDatetime


class AcceptedResourceOperation(Contract):
    status: Literal["pending", "running", "succeeded", "failed", "cancelled"]
    status_url: str
    events_url: str
    resource_id: UUID
    operation_id: UUID
    replayed: bool = False


class CurrentResourceOperationView(Contract):
    id: UUID
    status: Literal["pending", "running", "succeeded", "failed", "cancelled"]
    status_url: str
    events_url: str


class ResourceOperationView(Contract):
    id: UUID
    resource_id: UUID
    action: Literal["provision", "delete", "reconcile"]
    status: Literal["pending", "running", "succeeded", "failed", "cancelled"]
    attempts: int
    next_attempt_at: datetime
    error_code: str | None = None


class ResourceView(Contract):
    id: UUID
    project_id: UUID
    owner_id: UUID
    environment_id: UUID | None
    display_name: str
    template_id: str
    target_id: str
    size_id: str
    desired_state: DesiredState
    status: ResourceStatus
    revision: int
    created_at: AwareDatetime
    expires_at: AwareDatetime
    failure_code: str | None = None
    current_operation: CurrentResourceOperationView | None = None


class ResourcePage(Contract):
    items: list[ResourceView]
    next_cursor: str | None


class ConnectionView(Contract):
    connection_string: str = Field(repr=False)
    host: str
    port: int
    database: str
    user: str
    instructions: str


class VirtualMachineEndpointView(Contract):
    host: str
    port: int
    expires_at: AwareDatetime
    instructions: str
