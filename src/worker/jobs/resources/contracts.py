"""Durable resource execution and infrastructure provider contracts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from hub.domain.environments.instance import EnvironmentInstance
from hub.domain.resources.operation import OperationAction, ResourceOperation
from hub.domain.resources.resource import Resource as DomainResource
from hub.domain.resources.specification import (
    DatabaseSpecification,
    ResourceSpecification,
    VirtualMachineSpecification,
)
from shared.database_credentials import DatabaseCredentials

__all__ = ["DatabaseCredentials", "ResourceCredentialCipher"]


class ResourceCredentialCipher(Protocol):
    def encrypt(self, resource_id: UUID, credentials: DatabaseCredentials) -> bytes: ...

    def decrypt(self, resource_id: UUID, ciphertext: bytes, key_id: str) -> DatabaseCredentials: ...


class ProviderFailure(Exception):
    def __init__(self, code: str = "provider_unavailable", uncertain: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain


class ResourceProviderLifecycle(ABC):
    @abstractmethod
    def close(self) -> None:
        """Release provider-local clients when its owning process stops."""

    @abstractmethod
    async def discover(self, installation_id: UUID) -> tuple[UUID, ...]: ...


class DatabaseProvider(ResourceProviderLifecycle):
    @abstractmethod
    async def provision(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint: ...

    @abstractmethod
    async def delete(self, claim: DatabaseExecutionClaim) -> DeletionObservation: ...

    @abstractmethod
    async def inspect(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint | None: ...


class ComputeProvider(ResourceProviderLifecycle):
    @abstractmethod
    async def provision(self, claim: ComputeExecutionClaim) -> ResourceProviderEndpoint: ...

    @abstractmethod
    async def delete(self, claim: ComputeExecutionClaim) -> DeletionObservation: ...

    @abstractmethod
    async def inspect(self, claim: ComputeExecutionClaim) -> ResourceProviderEndpoint | None: ...


class DatabaseCredentialGenerator(ABC):
    @abstractmethod
    def generate(self) -> DatabaseCredentials: ...


@dataclass(frozen=True, slots=True)
class ResourceExecutionClaim:
    operation_id: UUID
    resource_id: UUID
    installation_id: UUID
    generation: int
    claim_token: UUID
    action: OperationAction
    target_id: str
    specification: ResourceSpecification
    credentials: DatabaseCredentials | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.operation_id, UUID)
            or not isinstance(self.resource_id, UUID)
            or not isinstance(self.installation_id, UUID)
            or not isinstance(self.claim_token, UUID)
            or isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 1
            or not isinstance(self.action, str)
            or self.action not in {"provision", "delete", "reconcile"}
            or not isinstance(self.target_id, str)
            or not self.target_id
            or not isinstance(self.specification, ResourceSpecification)
            or self.target_id != self.specification.target_id
            or (
                self.action in {"provision", "reconcile"}
                and isinstance(self.specification, DatabaseSpecification)
                and not isinstance(self.credentials, DatabaseCredentials)
            )
            or (self.action == "delete" and self.credentials is not None)
            or (
                not isinstance(self.specification, DatabaseSpecification)
                and self.credentials is not None
            )
        ):
            raise ValueError("Resource execution claim is invalid.")


@dataclass(frozen=True, slots=True)
class DatabaseExecutionClaim(ResourceExecutionClaim):
    specification: DatabaseSpecification

    def __post_init__(self) -> None:
        ResourceExecutionClaim.__post_init__(self)
        if not isinstance(self.specification, DatabaseSpecification):
            raise ValueError("Database execution claim requires a database specification.")

    @classmethod
    def from_execution_claim(cls, claim: ResourceExecutionClaim) -> DatabaseExecutionClaim:
        if not isinstance(claim.specification, DatabaseSpecification):
            raise ValueError("Resource execution claim does not contain a database specification.")
        return cls(
            operation_id=claim.operation_id,
            resource_id=claim.resource_id,
            installation_id=claim.installation_id,
            generation=claim.generation,
            claim_token=claim.claim_token,
            action=claim.action,
            target_id=claim.target_id,
            specification=claim.specification,
            credentials=claim.credentials,
        )


@dataclass(frozen=True, slots=True)
class ComputeExecutionClaim(ResourceExecutionClaim):
    specification: VirtualMachineSpecification

    def __post_init__(self) -> None:
        ResourceExecutionClaim.__post_init__(self)
        if not isinstance(self.specification, VirtualMachineSpecification):
            raise ValueError("Compute execution claim requires a virtual-machine specification.")

    @classmethod
    def from_execution_claim(cls, claim: ResourceExecutionClaim) -> ComputeExecutionClaim:
        if not isinstance(claim.specification, VirtualMachineSpecification):
            raise ValueError(
                "Resource execution claim does not contain a virtual-machine specification."
            )
        return cls(
            operation_id=claim.operation_id,
            resource_id=claim.resource_id,
            installation_id=claim.installation_id,
            generation=claim.generation,
            claim_token=claim.claim_token,
            action=claim.action,
            target_id=claim.target_id,
            specification=claim.specification,
            credentials=claim.credentials,
        )


@dataclass(frozen=True, slots=True)
class ResourceProviderEndpoint:
    host: str
    port: int
    provider_id: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.host, str)
            or not self.host
            or isinstance(self.port, bool)
            or not isinstance(self.port, int)
            or not 1 <= self.port <= 65535
            or (
                self.provider_id is not None
                and (
                    not isinstance(self.provider_id, str)
                    or not self.provider_id
                    or self.provider_id != self.provider_id.strip()
                    or len(self.provider_id) > 255
                    or any(
                        character.isspace() or ord(character) < 32 for character in self.provider_id
                    )
                )
            )
        ):
            raise ValueError("Resource provider endpoint observation is invalid.")


@dataclass(frozen=True, slots=True)
class DeletionObservation:
    absent: bool
    observed_owned_object: bool


@dataclass(frozen=True, slots=True)
class ExpiredResourceCandidate:
    resource: DomainResource
    deletion_operation: ResourceOperation | None
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class ResourceOperationCandidate:
    resource: DomainResource
    operation: ResourceOperation
    deletion_operation: ResourceOperation | None
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class ResourceDeletionCandidate:
    resource: DomainResource
    operation: ResourceOperation
    provisioning_operations: tuple[ResourceOperation, ...]
    observed_at: datetime
    environments: tuple[EnvironmentInstance, ...] = ()


@dataclass(frozen=True, slots=True)
class ResourceClaimCandidate:
    resource: DomainResource
    operation: ResourceOperation
    deletion_operation: ResourceOperation | None
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class ResourceReconciliationCandidate:
    resource: DomainResource
    provider_present: bool
    deletion_operation: ResourceOperation | None
    reconciliation_operation: ResourceOperation | None
    observed_at: datetime


class ResourceExecutionRepository(ABC):
    @abstractmethod
    async def claim_candidate(
        self,
        *,
        operation_id: UUID | None,
        action: OperationAction | None = None,
    ) -> ResourceClaimCandidate | None: ...

    @abstractmethod
    async def get_resource_credentials(self, resource_id: UUID) -> DatabaseCredentials | None: ...

    @abstractmethod
    async def persist_claim(
        self,
        *,
        expected: ResourceClaimCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        credentials_to_store: DatabaseCredentials | None,
    ) -> bool: ...

    @abstractmethod
    async def persist_claim_transition(
        self,
        *,
        expected: ResourceClaimCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        deletion_operation_update: ResourceOperation | None,
        retry_at: datetime | None,
        deletion_enqueue_at: datetime | None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_operation_ids(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]: ...

    @abstractmethod
    async def operation_candidate(
        self, claim: ResourceExecutionClaim
    ) -> ResourceOperationCandidate | None: ...

    @abstractmethod
    async def persist_heartbeat(
        self,
        *,
        claim: ResourceExecutionClaim,
        expected: ResourceOperationCandidate,
        operation: ResourceOperation,
    ) -> bool: ...

    @abstractmethod
    async def environment_readiness_candidates(
        self, resource: DomainResource
    ) -> tuple[EnvironmentInstance, ...]: ...

    @abstractmethod
    async def persist_failure(
        self,
        *,
        claim: ResourceExecutionClaim,
        expected: ResourceOperationCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        deletion_operation_update: ResourceOperation | None,
        retry_at: datetime | None,
        deletion_enqueue_at: datetime | None,
    ) -> bool: ...

    @abstractmethod
    async def persist_cancellation(
        self,
        *,
        claim: ResourceExecutionClaim,
        expected: ResourceOperationCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        deletion_operation_update: ResourceOperation,
        enqueue_at: datetime | None,
    ) -> bool: ...

    @abstractmethod
    async def persist_ready(
        self,
        *,
        claim: ResourceExecutionClaim,
        expected: ResourceOperationCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        expected_environments: tuple[EnvironmentInstance, ...],
        environments: tuple[EnvironmentInstance, ...],
        preview_handoffs: tuple[tuple[UUID, UUID], ...],
    ) -> bool: ...

    @abstractmethod
    async def deletion_candidate(
        self, claim: ResourceExecutionClaim
    ) -> ResourceDeletionCandidate | None: ...

    @abstractmethod
    async def persist_deletion(
        self,
        *,
        claim: ResourceExecutionClaim,
        expected: ResourceDeletionCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        cancelled_operations: tuple[ResourceOperation, ...],
        retry_at: datetime | None,
        release_reservation: bool,
        delete_resource_credentials: bool,
        environments: tuple[EnvironmentInstance, ...] = (),
    ) -> bool: ...

    @abstractmethod
    async def find_expired_resources(self) -> tuple[ExpiredResourceCandidate, ...]: ...

    @abstractmethod
    async def schedule_deletion(
        self,
        *,
        expected_revision: int,
        expected_operation: ResourceOperation | None,
        resource: DomainResource,
        operation: ResourceOperation,
        enqueue: bool,
    ) -> bool: ...

    @abstractmethod
    async def reconciliation_candidates(
        self, *, target_id: str, resource_ids: tuple[UUID, ...]
    ) -> tuple[ResourceReconciliationCandidate, ...]: ...

    @abstractmethod
    async def record_provider_orphans(self, resource_ids: tuple[UUID, ...]) -> None: ...

    @abstractmethod
    async def persist_reconciliation(
        self,
        *,
        expected: ResourceReconciliationCandidate,
        resource: DomainResource,
        deletion_operation_update: ResourceOperation | None,
        deletion_enqueue: bool,
        reconciliation_operation_update: ResourceOperation | None,
        reconciliation_enqueue: bool,
    ) -> bool: ...
