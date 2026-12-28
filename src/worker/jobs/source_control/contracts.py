"""Durable worker execution contract for accepted source preparations."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from hub.application.interfaces.source_control import GitHubInstallation
from hub.domain.source_control.repository import RepositorySlug
from hub.domain.source_control.source_preparation import SourcePreparation


@dataclass(frozen=True, slots=True)
class SourcePreparationClaim:
    preparation: SourcePreparation
    claim_token: UUID
    repository: RepositorySlug | None
    credential: GitHubInstallation | None
    unavailable_code: str | None = None


class SourcePreparationExecutionQueue(ABC):
    @abstractmethod
    async def claim_candidate(
        self, *, preparation_id: UUID, generation: int
    ) -> SourcePreparationClaim | None: ...

    @abstractmethod
    async def persist_transition(
        self,
        *,
        expected: SourcePreparationClaim,
        updated: SourcePreparation,
        available_at: datetime | None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable(self, *, limit: int = 100) -> tuple[tuple[UUID, int], ...]: ...
