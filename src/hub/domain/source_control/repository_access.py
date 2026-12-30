"""ConnectedRepository-level participant roles."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError


class RepositoryRole(StrEnum):
    EDITOR = "editor"
    VIEWER = "viewer"

    @classmethod
    def parse(cls, value: str) -> RepositoryRole:
        try:
            return cls(value)
        except (TypeError, ValueError) as error:
            raise DomainError("ConnectedRepository role must be editor or viewer.") from error


@dataclass(frozen=True, slots=True)
class RepositoryAccess:
    project_id: UUID
    repository_id: UUID
    user_id: UUID
    role: RepositoryRole

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, UUID) for value in (self.project_id, self.repository_id, self.user_id)
        ):
            raise DomainError("ConnectedRepository access identities must be UUIDs.")
        if not isinstance(self.role, RepositoryRole):
            raise DomainError("ConnectedRepository role is invalid.")
