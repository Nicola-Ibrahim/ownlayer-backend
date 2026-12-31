"""Infrastructure resource and lifecycle HTTP models."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, Field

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
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "environment_id": "c2b45eda-153c-4288-9520-b30c4a3449b2",
                    "version": "postgres-16",
                    "display_name": "temporary-integration-db",
                    "template_id": "postgres",
                    "target_id": "local-docker",
                    "size_id": "small",
                    "ttl_seconds": 3600,
                }
            ]
        }
    )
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
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "status": "pending",
                    "status_url": (
                        "/api/v1/projects/{project_id}/resource-operations/{operation_id}"
                    ),
                    "events_url": (
                        "/api/v1/projects/{project_id}/resource-operations/{operation_id}/events"
                    ),
                    "resource_id": "4e8dbe0a-978f-4455-adca-6e9783340edc",
                    "operation_id": "6af51f60-1d41-47d1-84e2-672eebf25344",
                    "replayed": False,
                }
            ]
        }
    )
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
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "6af51f60-1d41-47d1-84e2-672eebf25344",
                    "resource_id": "4e8dbe0a-978f-4455-adca-6e9783340edc",
                    "action": "provision",
                    "status": "running",
                    "attempts": 1,
                    "next_attempt_at": "2026-12-26T14:30:00Z",
                    "error_code": None,
                }
            ]
        }
    )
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
