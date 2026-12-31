"""Temporary developer resource aggregate and lifecycle behavior."""

import ipaddress
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError, ResourceNotReady, TransitionViolation
from hub.domain.resources.lease import ResourceLease
from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.specification import ResourceSpecification


class ResourceStatus(StrEnum):
    PENDING = "pending"
    PROVISIONING = "provisioning"
    READY = "ready"
    FAILED = "failed"
    DELETING = "deleting"
    CLEANUP_FAILED = "cleanup_failed"
    DELETED = "deleted"


_FAILURE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,79}$")


class DesiredState(StrEnum):
    RUNNING = "running"
    DELETED = "deleted"


class DeletionReason(StrEnum):
    REQUESTED = "requested"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    PR_CLOSED = "pr_closed"
    PROVISION_FAILED = "provision_failed"


@dataclass(frozen=True, slots=True)
class ResourceName:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str):
            raise DomainError("Resource name must be a string.")
        normalized = self.value.strip()
        if not normalized or len(normalized) > 100:
            raise DomainError("Resource name must contain between 1 and 100 characters.")
        object.__setattr__(self, "value", normalized)


@dataclass(frozen=True, slots=True)
class ResourceRevision:
    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int) or self.value < 1:
            raise DomainError("Resource revision must be a positive integer.")


@dataclass(frozen=True, slots=True)
class ResourceFailureResolution:
    resource: Resource
    request_deletion: bool


@dataclass(frozen=True, slots=True)
class ResourceEndpoint:
    host: str
    port: int

    def __post_init__(self) -> None:
        valid_host = False
        if isinstance(self.host, str):
            try:
                ipaddress.ip_address(self.host)
                valid_host = True
            except ValueError:
                labels = self.host.split(".")
                valid_host = len(self.host) <= 253 and all(
                    re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                    is not None
                    for label in labels
                )
        if (
            not isinstance(self.host, str)
            or not self.host.strip()
            or self.host != self.host.strip()
            or len(self.host) > 253
            or any(character.isspace() for character in self.host)
            or not valid_host
            or isinstance(self.port, bool)
            or not isinstance(self.port, int)
            or not 1 <= self.port <= 65535
        ):
            raise DomainError("Resource endpoint is invalid.")


@dataclass(frozen=True, slots=True)
class Resource:
    id: UUID
    project_id: UUID
    environment_id: UUID | None
    owner_id: UUID
    installation_id: UUID
    name: ResourceName
    specification: ResourceSpecification
    lease: ResourceLease
    desired_state: DesiredState
    status: ResourceStatus
    revision: int
    generation: int
    failure_code: str | None = None
    deletion_reason: DeletionReason | None = None
    endpoint: ResourceEndpoint | None = None
    deleted_at: datetime | None = None
    provider_id: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, UUID)
            or not isinstance(self.project_id, UUID)
            or (self.environment_id is not None and not isinstance(self.environment_id, UUID))
            or not isinstance(self.owner_id, UUID)
            or not isinstance(self.installation_id, UUID)
        ):
            raise DomainError("Resource identity and ownership references are invalid.")
        if (
            not isinstance(self.name, ResourceName)
            or not isinstance(self.specification, ResourceSpecification)
            or not isinstance(self.lease, ResourceLease)
        ):
            raise DomainError("Resource name, specification, or lease is invalid.")
        if (
            isinstance(self.revision, bool)
            or not isinstance(self.revision, int)
            or self.revision < 1
            or isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 1
        ):
            raise DomainError("Resource revision and generation must be positive.")
        if not isinstance(self.status, ResourceStatus) or not isinstance(
            self.desired_state, DesiredState
        ):
            raise DomainError("Resource lifecycle state is invalid.")
        if self.deletion_reason is not None and not isinstance(
            self.deletion_reason, DeletionReason
        ):
            raise DomainError("Resource deletion reason is invalid.")
        if self.endpoint is not None and not isinstance(self.endpoint, ResourceEndpoint):
            raise DomainError("Resource endpoint is invalid.")
        if self.provider_id is not None:
            self._validate_provider_id(self.provider_id)
        if self.failure_code is not None and (
            not isinstance(self.failure_code, str) or not _FAILURE_CODE.fullmatch(self.failure_code)
        ):
            raise DomainError("Resource failure code is invalid.")
        if self.status in {ResourceStatus.FAILED, ResourceStatus.CLEANUP_FAILED}:
            if self.failure_code is None:
                raise DomainError("A failed resource must include a failure code.")
        if self.deleted_at is not None:
            if (
                not isinstance(self.deleted_at, datetime)
                or self.deleted_at.tzinfo is None
                or self.deleted_at.utcoffset() is None
                or self.deleted_at < self.lease.created_at
            ):
                raise DomainError("Resource deletion confirmation time is invalid.")
        if (self.status is ResourceStatus.DELETED) != (self.deleted_at is not None):
            raise DomainError("Only a confirmed deleted resource may have a deletion time.")
        if self.status is ResourceStatus.DELETED and self.failure_code is not None:
            raise DomainError("A deleted resource cannot retain an active failure code.")
        allowed_statuses = (
            {
                ResourceStatus.PENDING,
                ResourceStatus.PROVISIONING,
                ResourceStatus.READY,
                ResourceStatus.FAILED,
            }
            if self.desired_state is DesiredState.RUNNING
            else {
                ResourceStatus.DELETING,
                ResourceStatus.CLEANUP_FAILED,
                ResourceStatus.DELETED,
            }
        )
        if self.status not in allowed_statuses:
            raise DomainError("Resource desired and observed lifecycle states are inconsistent.")
        if (self.status is ResourceStatus.READY) != (self.endpoint is not None):
            raise DomainError("A ready resource must have exactly one active endpoint.")
        if self.status is ResourceStatus.DELETED and self.endpoint is not None:
            raise DomainError("A deleted resource cannot expose an active endpoint.")

    @property
    def created_at(self) -> datetime:
        return self.lease.created_at

    @classmethod
    def request(
        cls,
        *,
        resource_id: UUID,
        project_id: UUID,
        environment_id: UUID,
        owner_id: UUID,
        installation_id: UUID,
        name: ResourceName,
        specification: ResourceSpecification,
        now: datetime,
        ttl_seconds: int,
        max_lifetime_seconds: int,
    ) -> Resource:
        if not isinstance(specification, ResourceSpecification):
            raise DomainError("Resource specification is invalid.")
        if (
            min(specification.cpu_millis, specification.memory_bytes, specification.storage_bytes)
            < 1
        ):
            raise DomainError("New resources require positive CPU, memory, and storage sizing.")
        lease = ResourceLease.start(
            now, ttl_seconds=ttl_seconds, max_lifetime_seconds=max_lifetime_seconds
        )
        return cls(
            id=resource_id,
            project_id=project_id,
            environment_id=environment_id,
            owner_id=owner_id,
            installation_id=installation_id,
            name=name,
            specification=specification,
            lease=lease,
            desired_state=DesiredState.RUNNING,
            status=ResourceStatus.PENDING,
            revision=1,
            generation=1,
        )

    def renew(
        self, *, expected_revision: ResourceRevision, requested_expiry: datetime, now: datetime
    ) -> Resource:
        if self.revision != expected_revision.value:
            raise ResourceRevisionConflict("Resource revision changed.")
        if self.desired_state is not DesiredState.RUNNING:
            raise TransitionViolation("A resource marked for deletion cannot be renewed.")
        if self.status not in {
            ResourceStatus.PENDING,
            ResourceStatus.PROVISIONING,
            ResourceStatus.READY,
        }:
            raise TransitionViolation("Resource status does not allow lease renewal.")
        return replace(
            self,
            lease=self.lease.renew(requested_expiry, now=now),
            revision=self.revision + 1,
        )

    def cap_maximum_lifetime_seconds(self, maximum_lifetime_seconds: int) -> Resource:
        lease = self.lease.cap_maximum_lifetime(maximum_lifetime_seconds)
        if lease == self.lease:
            return self
        return replace(self, lease=lease)

    def start_provisioning(self) -> Resource:
        if self.desired_state is not DesiredState.RUNNING or self.status not in {
            ResourceStatus.PENDING,
            ResourceStatus.PROVISIONING,
        }:
            raise TransitionViolation("Resource cannot start provisioning in its current state.")
        return self.record_status(ResourceStatus.PROVISIONING)

    def confirm_provisioning(
        self, endpoint: ResourceEndpoint, *, provider_id: str | None = None
    ) -> Resource:
        if self.desired_state is not DesiredState.RUNNING:
            raise TransitionViolation("A resource marked for deletion cannot become ready.")
        if not isinstance(endpoint, ResourceEndpoint):
            raise DomainError("Resource endpoint is invalid.")
        resolved_provider_id = self.provider_id if provider_id is None else provider_id
        if resolved_provider_id is not None:
            self._validate_provider_id(resolved_provider_id)
        if self.status is ResourceStatus.READY:
            if self.endpoint == endpoint and self.provider_id in {None, resolved_provider_id}:
                return replace(self, provider_id=resolved_provider_id)
            raise TransitionViolation(
                "A ready resource provider identity or endpoint cannot be replaced by provisioning."
            )
        status = transition_status(
            self.status, ResourceStatus.READY, desired_state=self.desired_state
        )
        return replace(
            self,
            status=status,
            failure_code=None,
            endpoint=endpoint,
            provider_id=resolved_provider_id,
        )

    def record_reconciliation(
        self, endpoint: ResourceEndpoint, *, provider_id: str | None = None
    ) -> Resource:
        if not self.can_reconcile:
            raise TransitionViolation("Only a ready resource can record reconciliation.")
        if not isinstance(endpoint, ResourceEndpoint):
            raise DomainError("Resource endpoint is invalid.")
        if provider_id is not None:
            self._validate_provider_id(provider_id)
        return replace(
            self,
            endpoint=endpoint,
            provider_id=self.provider_id if provider_id is None else provider_id,
        )

    @staticmethod
    def _validate_provider_id(provider_id: str) -> None:
        if (
            not isinstance(provider_id, str)
            or not provider_id
            or provider_id != provider_id.strip()
            or len(provider_id) > 255
            or any(character.isspace() or ord(character) < 32 for character in provider_id)
        ):
            raise DomainError("Resource provider identity is invalid.")

    def reject_provisioning(self, error_code: str) -> Resource:
        if self.desired_state is not DesiredState.RUNNING or self.status not in {
            ResourceStatus.PENDING,
            ResourceStatus.PROVISIONING,
        }:
            raise TransitionViolation("Resource cannot fail provisioning in its current state.")
        self._validate_failure_code(error_code)
        status = transition_status(
            self.status, ResourceStatus.FAILED, desired_state=self.desired_state
        )
        return replace(self, status=status, failure_code=error_code, endpoint=None)

    def accepted_at(self, accepted_at: datetime) -> Resource:
        """Rebase a validated lease after the quota locks have been acquired."""
        return replace(self, lease=self.lease.rebase(accepted_at))

    def request_deletion(self, reason: DeletionReason = DeletionReason.REQUESTED) -> Resource:
        if not isinstance(reason, DeletionReason):
            raise DomainError("Resource deletion reason is invalid.")
        if self.desired_state is DesiredState.DELETED:
            if self.status is ResourceStatus.CLEANUP_FAILED:
                return replace(
                    self,
                    status=ResourceStatus.DELETING,
                    revision=self.revision + 1,
                )
            return self
        return replace(
            self,
            desired_state=DesiredState.DELETED,
            status=ResourceStatus.DELETING,
            revision=self.revision + 1,
            generation=self.generation + 1,
            deletion_reason=reason,
            endpoint=None,
        )

    @property
    def deletion_generation(self) -> int:
        return self.generation + (self.desired_state is not DesiredState.DELETED)

    def request_deletion_operation(
        self,
        existing: ResourceOperation | None,
        *,
        operation_id: UUID,
        now: datetime,
        reason: DeletionReason = DeletionReason.REQUESTED,
    ) -> tuple[Resource, ResourceOperation, bool]:
        deleting = self.request_deletion(reason)
        if existing is None:
            operation = ResourceOperation.deletion_requested(
                operation_id=operation_id,
                resource_id=deleting.id,
                generation=deleting.generation,
                now=now,
            )
            return deleting, operation, True
        if (
            existing.resource_id != deleting.id
            or existing.resource_generation != deleting.generation
            or existing.action != "delete"
        ):
            raise TransitionViolation("Deletion operation does not match the resource generation.")
        if existing.status in {"failed", "cancelled"}:
            return deleting, existing.requeue(now), True
        return deleting, existing, False

    def lease_expired(self, now: datetime) -> bool:
        return self.lease.is_expired(now)

    def requires_deletion(self, now: datetime) -> bool:
        return self.desired_state is DesiredState.DELETED or self.lease_expired(now)

    def operation_cancellation_reason(
        self, *, operation_generation: int, now: datetime
    ) -> DeletionReason | None:
        if self.lease_expired(now):
            return DeletionReason.EXPIRED
        if self.desired_state is DesiredState.DELETED or operation_generation != self.generation:
            return DeletionReason.CANCELLED
        return None

    def operation_failed(
        self, operation: ResourceOperation, *, error_code: str
    ) -> ResourceFailureResolution:
        if operation.resource_id != self.id or operation.resource_generation != self.generation:
            raise TransitionViolation("Failed operation does not match the resource generation.")
        if operation.status not in {"pending", "failed"}:
            raise TransitionViolation("Operation failure must be retryable or terminal.")
        if operation.action == "provision" and operation.status == "pending":
            return ResourceFailureResolution(self, request_deletion=False)
        target = (
            ResourceStatus.CLEANUP_FAILED if operation.action == "delete" else ResourceStatus.FAILED
        )
        self._validate_failure_code(error_code)
        status = transition_status(self.status, target, desired_state=self.desired_state)
        failed = replace(self, status=status, failure_code=error_code, endpoint=None)
        return ResourceFailureResolution(failed, request_deletion=operation.action == "provision")

    @property
    def can_reconcile(self) -> bool:
        return self.status is ResourceStatus.READY and self.desired_state is DesiredState.RUNNING

    def reopen_cleanup(self) -> Resource:
        if (
            self.desired_state is not DesiredState.DELETED
            or self.status is not ResourceStatus.DELETED
        ):
            return self
        return replace(
            self,
            status=ResourceStatus.DELETING,
            revision=self.revision + 1,
            generation=self.generation + 1,
            deleted_at=None,
        )

    def request_reconciliation(
        self,
        existing: ResourceOperation | None,
        *,
        operation_id: UUID,
        now: datetime,
    ) -> ResourceOperation | None:
        if not self.can_reconcile:
            return None
        if existing is None:
            return ResourceOperation.reconciliation_requested(
                operation_id=operation_id,
                resource_id=self.id,
                generation=self.generation,
                now=now,
            )
        if (
            existing.action != "reconcile"
            or existing.resource_id != self.id
            or existing.resource_generation != self.generation
        ):
            raise DomainError("Reconciliation operation does not match the resource generation.")
        if existing.status in {"succeeded", "failed"}:
            if existing.completed_at is not None and now < existing.completed_at + timedelta(
                minutes=5
            ):
                return None
            return existing.requeue_reconciliation(now)
        return None

    def record_status(
        self,
        target: ResourceStatus,
    ) -> Resource:
        if target is ResourceStatus.DELETED:
            raise TransitionViolation("Use confirmed deletion behavior to delete a resource.")
        if target in {ResourceStatus.FAILED, ResourceStatus.CLEANUP_FAILED}:
            raise TransitionViolation("Use failure behavior to record a resource failure.")
        status = transition_status(
            self.status,
            target,
            desired_state=self.desired_state,
        )
        return replace(
            self,
            status=status,
            endpoint=self.endpoint if target is ResourceStatus.READY else None,
        )

    def record_cleanup_failure(self, error_code: str) -> Resource:
        if self.desired_state is not DesiredState.DELETED or self.status not in {
            ResourceStatus.DELETING,
            ResourceStatus.CLEANUP_FAILED,
        }:
            raise TransitionViolation("Resource is not in cleanup lifecycle state.")
        self._validate_failure_code(error_code)
        status = transition_status(
            self.status, ResourceStatus.CLEANUP_FAILED, desired_state=self.desired_state
        )
        return replace(self, status=status, failure_code=error_code, endpoint=None)

    @staticmethod
    def _validate_failure_code(error_code: str) -> None:
        if not isinstance(error_code, str) or not _FAILURE_CODE.fullmatch(error_code):
            raise DomainError("Resource failure code is invalid.")

    def confirm_deletion(
        self,
        *,
        now: datetime,
        provider_absent: bool,
        outstanding_provider_operations: bool,
    ) -> Resource:
        if not isinstance(provider_absent, bool) or not isinstance(
            outstanding_provider_operations, bool
        ):
            raise DomainError("Resource deletion observations must be boolean facts.")
        if not provider_absent or outstanding_provider_operations:
            raise TransitionViolation(
                "Resource deletion requires confirmed absence and no outstanding provider work."
            )
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise DomainError("Resource deletion confirmation time must be timezone-aware.")
        if now < self.lease.created_at:
            raise DomainError("Resource cannot be deleted before it was created.")
        if self.status is ResourceStatus.DELETED:
            return self if self.provider_id is None else replace(self, provider_id=None)
        if self.desired_state is not DesiredState.DELETED:
            raise TransitionViolation("Resource deletion was not requested.")
        status = transition_status(
            self.status,
            ResourceStatus.DELETED,
            desired_state=self.desired_state,
            deletion_confirmed=provider_absent,
            outstanding_provider_operations=outstanding_provider_operations,
        )
        return replace(
            self,
            status=status,
            endpoint=None,
            failure_code=None,
            deleted_at=now,
            provider_id=None,
        )

    def require_connection(self, now: datetime) -> None:
        if (
            self.status is not ResourceStatus.READY
            or self.desired_state is not DesiredState.RUNNING
            or self.lease.is_expired(now)
            or self.endpoint is None
        ):
            raise ResourceNotReady("Resource connection is not available.")


class ResourceRevisionConflict(DomainError):
    code = "resource_revision_conflict"


_ALLOWED_TRANSITIONS: dict[ResourceStatus, frozenset[ResourceStatus]] = {
    ResourceStatus.PENDING: frozenset(
        {ResourceStatus.PROVISIONING, ResourceStatus.FAILED, ResourceStatus.DELETING}
    ),
    ResourceStatus.PROVISIONING: frozenset(
        {ResourceStatus.READY, ResourceStatus.FAILED, ResourceStatus.DELETING}
    ),
    ResourceStatus.READY: frozenset({ResourceStatus.FAILED, ResourceStatus.DELETING}),
    ResourceStatus.FAILED: frozenset({ResourceStatus.DELETING}),
    ResourceStatus.DELETING: frozenset({ResourceStatus.CLEANUP_FAILED, ResourceStatus.DELETED}),
    ResourceStatus.CLEANUP_FAILED: frozenset({ResourceStatus.DELETING, ResourceStatus.DELETED}),
    ResourceStatus.DELETED: frozenset({ResourceStatus.DELETING}),
}


def transition_status(
    current: ResourceStatus,
    target: ResourceStatus,
    *,
    desired_state: DesiredState,
    deletion_confirmed: bool = False,
    outstanding_provider_operations: bool = True,
) -> ResourceStatus:
    if desired_state is DesiredState.DELETED and target not in {
        ResourceStatus.DELETING,
        ResourceStatus.CLEANUP_FAILED,
        ResourceStatus.DELETED,
    }:
        raise TransitionViolation(
            "A resource marked for deletion can only progress through cleanup."
        )
    if target is ResourceStatus.DELETED and desired_state is not DesiredState.DELETED:
        raise TransitionViolation("A resource must be marked for deletion before it is deleted.")
    if target is ResourceStatus.DELETED:
        if not deletion_confirmed:
            raise TransitionViolation(
                "A resource can be marked deleted only after provider absence is confirmed."
            )
        if outstanding_provider_operations:
            raise TransitionViolation(
                "A resource cannot be marked deleted while provider operations are unresolved."
            )
    if current == target:
        return current
    if target not in _ALLOWED_TRANSITIONS[current]:
        raise TransitionViolation(
            f"Transition from {current.value} to {target.value} is not allowed."
        )
    return target
