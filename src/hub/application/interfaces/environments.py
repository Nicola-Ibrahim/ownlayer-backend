"""Persistence contract for isolated environment-instance aggregates."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from hub.domain.environments.instance import EnvironmentInstance, EnvironmentInstanceStatus

if TYPE_CHECKING:
    from hub.application.environments.queries import EnvironmentInstanceResult
    from hub.application.environments.request_preview_environment import (
        PreviewEnvironmentAccepted,
        RequestPreviewEnvironmentCommand,
        ResolvedPreviewSource,
    )
    from identity.contracts import AuthenticatedPrincipal


class PreviewEnvironmentAcceptanceAccess(Protocol):
    """Accept preview state in a fresh ACTION transaction after provider resolution."""

    async def accept(
        self,
        command: RequestPreviewEnvironmentCommand,
        source: ResolvedPreviewSource,
        *,
        principal: AuthenticatedPrincipal,
    ) -> PreviewEnvironmentAccepted: ...


class EnvironmentInstanceRepository(ABC):
    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    @abstractmethod
    async def get(self, *, project_id: UUID, instance_id: UUID) -> EnvironmentInstance | None: ...

    @abstractmethod
    async def get_for_build(
        self, *, project_id: UUID, build_id: UUID
    ) -> EnvironmentInstance | None: ...

    @abstractmethod
    async def has_instances_for_definition(
        self, *, project_id: UUID, definition_id: UUID
    ) -> bool: ...

    @abstractmethod
    async def add(self, instance: EnvironmentInstance) -> None: ...

    @abstractmethod
    async def save(self, instance: EnvironmentInstance) -> bool: ...

    @abstractmethod
    async def expired(self, *, now: datetime, limit: int) -> tuple[tuple[UUID, UUID], ...]: ...

    @abstractmethod
    async def preview_instances(
        self, *, after: UUID | None, limit: int
    ) -> tuple[EnvironmentInstance, ...]: ...

    @abstractmethod
    async def preview_instances_for_pull_request(
        self, *, project_id: UUID, repository_id: UUID, pull_request_number: int
    ) -> tuple[EnvironmentInstance, ...]: ...


class EnvironmentInstanceReader(ABC):
    """Project-scoped read model access for environment monitoring queries."""

    @abstractmethod
    async def get_result(
        self, *, project_id: UUID, instance_id: UUID
    ) -> EnvironmentInstanceResult | None: ...

    @abstractmethod
    async def list(
        self,
        *,
        project_id: UUID,
        after: UUID | None,
        limit: int,
        status: EnvironmentInstanceStatus | None,
    ) -> tuple[EnvironmentInstanceResult, ...]: ...
