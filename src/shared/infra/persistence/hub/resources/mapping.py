"""SQLAlchemy row mapping for the resource aggregate."""

from datetime import UTC, datetime
from typing import cast

from hub.domain.errors import DomainError
from hub.domain.resources.lease import ResourceLease
from hub.domain.resources.operation import (
    OperationAction,
    OperationStatus,
    ResourceOperation,
)
from hub.domain.resources.resource import (
    DeletionReason,
    DesiredState,
    Resource,
    ResourceEndpoint,
    ResourceName,
    ResourceStatus,
)
from hub.domain.resources.specification import (
    DatabaseSpecification,
    ResourceSpecification,
    VirtualMachineSpecification,
)
from shared.infra.persistence.hub.resources.models import ResourceOperationRow, ResourceRow


def resource_operation_from_row(row: ResourceOperationRow) -> ResourceOperation:
    return ResourceOperation(
        id=row.id,
        resource_id=row.resource_id,
        resource_generation=row.resource_generation,
        action=cast(OperationAction, row.action),
        status=cast(OperationStatus, row.status),
        attempts=row.attempts,
        next_attempt_at=row.next_attempt_at,
        deadline_at=row.deadline_at,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
        heartbeat_at=row.heartbeat_at,
        provider_outcome_uncertain=row.provider_outcome_uncertain,
        error_code=row.error_code,
        completed_at=row.completed_at,
    )


def operation_row_from_state(
    operation: ResourceOperation, *, created_at: datetime
) -> ResourceOperationRow:
    return ResourceOperationRow(
        id=operation.id,
        resource_id=operation.resource_id,
        resource_generation=operation.resource_generation,
        action=operation.action,
        status=operation.status,
        attempts=operation.attempts,
        next_attempt_at=operation.next_attempt_at,
        deadline_at=operation.deadline_at,
        claim_token=operation.claim_token,
        claim_expires_at=operation.claim_expires_at,
        heartbeat_at=operation.heartbeat_at,
        provider_outcome_uncertain=operation.provider_outcome_uncertain,
        error_code=operation.error_code,
        completed_at=operation.completed_at,
        created_at=created_at,
    )


def resource_row_from_state(resource: Resource) -> ResourceRow:
    specification = resource.specification
    configuration = {
        "specification_type": (
            "virtual_machine"
            if isinstance(specification, VirtualMachineSpecification)
            else "database"
        ),
        "version": specification.version,
        "max_lifetime_seconds": resource.lease.max_lifetime_seconds,
        "cpu_millis": specification.cpu_millis,
        "memory_bytes": specification.memory_bytes,
        "storage_bytes": specification.storage_bytes,
        "storage_enforcement": specification.storage_enforcement,
    }
    if isinstance(specification, VirtualMachineSpecification):
        configuration.update(
            {
                "image_id": specification.image_id,
                "image_owner_id": specification.image_owner_id,
                "network_profile_id": specification.network_profile_id,
            }
        )
    return ResourceRow(
        id=resource.id,
        environment_id=resource.environment_id,
        owner_id=resource.owner_id,
        project_id=resource.project_id,
        display_name=resource.name.value,
        template_id=specification.template_id,
        target_id=specification.target_id,
        size_id=specification.size_id,
        configuration=configuration,
        desired_state=resource.desired_state.value,
        status=resource.status.value,
        revision=resource.revision,
        generation=resource.generation,
        provider_id=resource.provider_id,
        installation_id=resource.installation_id,
        created_at=resource.created_at,
        expires_at=resource.lease.expires_at,
    )


def apply_resource_operation(row: ResourceOperationRow, operation: ResourceOperation) -> None:
    row.status = operation.status
    row.attempts = operation.attempts
    row.next_attempt_at = operation.next_attempt_at
    row.claim_token = operation.claim_token
    row.claim_expires_at = operation.claim_expires_at
    row.heartbeat_at = operation.heartbeat_at
    row.provider_outcome_uncertain = operation.provider_outcome_uncertain
    row.error_code = operation.error_code
    row.completed_at = operation.completed_at


def resource_from_row(resource: ResourceRow) -> Resource:
    maximum = int(resource.configuration.get("max_lifetime_seconds", 86400))
    specification_values = (
        resource.template_id,
        str(resource.configuration.get("version", "unknown")),
        resource.target_id,
        resource.size_id,
        int(resource.configuration.get("cpu_millis", 0)),
        int(resource.configuration.get("memory_bytes", 0)),
        int(resource.configuration.get("storage_bytes", 0)),
        str(resource.configuration.get("storage_enforcement", "reservation_only")),
    )
    if resource.configuration.get("specification_type") == "virtual_machine":
        specification: ResourceSpecification | VirtualMachineSpecification = (
            VirtualMachineSpecification(
                *specification_values,
                image_id=str(resource.configuration.get("image_id", "")),
                image_owner_id=str(resource.configuration.get("image_owner_id", "")),
                network_profile_id=str(resource.configuration.get("network_profile_id", "")),
            )
        )
    elif resource.configuration.get("specification_type") in {None, "database"}:
        specification = DatabaseSpecification(*specification_values)
    else:
        raise DomainError("Persisted resource specification type is unsupported.")
    return Resource(
        id=resource.id,
        project_id=resource.project_id,
        environment_id=resource.environment_id,
        owner_id=resource.owner_id,
        installation_id=resource.installation_id,
        name=ResourceName(resource.display_name),
        specification=specification,
        lease=ResourceLease(
            resource.created_at.astimezone(UTC),
            resource.expires_at.astimezone(UTC),
            maximum,
        ),
        desired_state=DesiredState(resource.desired_state),
        status=ResourceStatus(resource.status),
        revision=resource.revision,
        generation=resource.generation,
        provider_id=resource.provider_id,
        failure_code=resource.failure_code,
        deletion_reason=(
            DeletionReason(resource.deletion_reason) if resource.deletion_reason else None
        ),
        endpoint=(
            ResourceEndpoint(str(resource.endpoint["host"]), int(resource.endpoint["port"]))
            if resource.endpoint is not None
            else None
        ),
        deleted_at=resource.deleted_at.astimezone(UTC) if resource.deleted_at is not None else None,
    )


def apply_resource_state(resource: ResourceRow, state: Resource) -> None:
    resource.desired_state = state.desired_state.value
    resource.status = state.status.value
    resource.revision = state.revision
    resource.generation = state.generation
    resource.provider_id = state.provider_id
    resource.expires_at = state.lease.expires_at
    resource.failure_code = state.failure_code
    resource.deletion_reason = state.deletion_reason.value if state.deletion_reason else None
    resource.endpoint = (
        {"host": state.endpoint.host, "port": state.endpoint.port}
        if state.endpoint is not None
        else None
    )
    resource.deleted_at = state.deleted_at
