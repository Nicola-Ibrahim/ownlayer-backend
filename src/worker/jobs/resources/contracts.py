"""Worker resource execution and provider contracts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from ownlayer_contracts.resources import (
    DatabaseExecutionSpecification,
    ResourceExecutionContext,
    ResourceExecutionContextRequest,
    ResourceExecutionSpecification,
    ResourceProviderEndpointMessage,
    VirtualMachineExecutionSpecification,
)
from shared.database_credentials import DatabaseCredentials


class ResourceExecutionContextReader(ABC):
    @abstractmethod
    async def get(self, request: ResourceExecutionContextRequest) -> ResourceExecutionContext: ...


class ProviderFailure(Exception):
    def __init__(self, code: str = "provider_unavailable", uncertain: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain


@dataclass(frozen=True, slots=True)
class ResourceExecutionClaim:
    operation_id: UUID
    resource_id: UUID
    installation_id: UUID
    generation: int
    claim_token: UUID
    action: Literal["provision", "delete", "reconcile"]
    target_id: str
    specification: ResourceExecutionSpecification
    credentials: DatabaseCredentials | None = field(default=None, repr=False)
    provider_id: str | None = None

    def __post_init__(self) -> None:
        expects_credentials = self.action != "delete" and isinstance(
            self.specification, DatabaseExecutionSpecification
        )
        if (
            not isinstance(self.operation_id, UUID)
            or not isinstance(self.resource_id, UUID)
            or not isinstance(self.installation_id, UUID)
            or not isinstance(self.claim_token, UUID)
            or isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 1
            or self.action not in {"provision", "delete", "reconcile"}
            or not self.target_id
            or self.target_id != self.specification.target_id
            or (expects_credentials and not isinstance(self.credentials, DatabaseCredentials))
            or (not expects_credentials and self.credentials is not None)
        ):
            raise ValueError("Resource execution claim is invalid")

    @classmethod
    def from_context(
        cls, context: ResourceExecutionContext, *, claim_token: UUID
    ) -> ResourceExecutionClaim:
        credentials = None
        if context.database_user is not None:
            credentials = DatabaseCredentials(
                user=context.database_user,
                database=context.database_name or "",
                password=(
                    context.database_password.get_secret_value()
                    if context.database_password is not None
                    else ""
                ),
                administrator_password=(
                    context.database_administrator_password.get_secret_value()
                    if context.database_administrator_password is not None
                    else ""
                ),
            )
        return cls(
            operation_id=context.operation_id,
            resource_id=context.resource_id,
            installation_id=context.installation_id,
            generation=context.generation,
            claim_token=claim_token,
            action=context.action,
            target_id=context.target_id,
            specification=context.specification,
            credentials=credentials,
            provider_id=context.provider_id,
        )


@dataclass(frozen=True, slots=True)
class ResourceExecutionLease:
    operation_id: UUID
    resource_id: UUID
    installation_id: UUID
    generation: int
    action: Literal["provision", "delete", "reconcile"]
    target_id: str
    specification: ResourceExecutionSpecification
    provider_id: str | None
    attempt: int
    claim_token: UUID
    deadline_at: datetime


@dataclass(frozen=True, slots=True)
class DatabaseExecutionClaim(ResourceExecutionClaim):
    specification: DatabaseExecutionSpecification

    def __post_init__(self) -> None:
        if not isinstance(self.specification, DatabaseExecutionSpecification):
            raise ValueError("Database execution claim requires a database specification")
        super(DatabaseExecutionClaim, self).__post_init__()


@dataclass(frozen=True, slots=True)
class ComputeExecutionClaim(ResourceExecutionClaim):
    specification: VirtualMachineExecutionSpecification

    def __post_init__(self) -> None:
        if (
            not isinstance(self.specification, VirtualMachineExecutionSpecification)
            or self.credentials is not None
        ):
            raise ValueError("Compute execution claim is invalid")
        super(ComputeExecutionClaim, self).__post_init__()


@dataclass(frozen=True, slots=True)
class ResourceProviderEndpoint:
    host: str
    port: int
    provider_id: str | None = None


@dataclass(frozen=True, slots=True)
class DeletionObservation:
    absent: bool
    observed_owned_object: bool
    outstanding_provider_operations: bool = False


class ResourceProviderLifecycle(ABC):
    @abstractmethod
    def close(self) -> None: ...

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


class ResourceExecutionRepository(Protocol):
    async def accept(self, context: ResourceExecutionContext) -> bool | None: ...

    async def claim(self, operation_id: UUID) -> ResourceExecutionLease | None: ...

    async def heartbeat(self, execution: ResourceExecutionLease) -> bool: ...

    async def finish(
        self,
        execution: ResourceExecutionLease,
        *,
        outcome: Literal["succeeded", "failed", "uncertain"],
        error_code: str | None = None,
        endpoint: ResourceProviderEndpointMessage | None = None,
        provider_absent: bool | None = None,
        outstanding_provider_operations: bool = False,
    ) -> bool: ...

    async def recover_due(self, *, limit: int = 100) -> int: ...


class ResourceProviderMapping(Protocol):
    def get(self, key: str) -> DatabaseProvider | ComputeProvider | None: ...
