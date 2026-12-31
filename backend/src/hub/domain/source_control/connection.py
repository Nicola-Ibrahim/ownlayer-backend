"""Project-owned authorization connections to source-control providers."""

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import UUID

from hub.domain.errors import DomainError

if TYPE_CHECKING:
    from hub.domain.source_control.repository import ConnectedRepository


class SourceControlProvider(StrEnum):
    GITHUB = "github"


@dataclass(frozen=True, slots=True)
class SourceControlConnection:
    id: UUID
    project_id: UUID
    provider: SourceControlProvider
    account_login: str
    connected_by: UUID
    connected: bool = True
    installation_id: int | None = None
    account_id: int | None = None
    github_user_id: int | None = None
    github_user_login: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, UUID)
            or not isinstance(self.project_id, UUID)
            or not isinstance(self.connected_by, UUID)
        ):
            raise DomainError("Source-control connection identities must be UUIDs.")
        if not isinstance(self.provider, SourceControlProvider):
            raise DomainError("Source-control provider is unsupported.")
        if not isinstance(self.connected, bool):
            raise DomainError("Source-control connection lifecycle state is invalid.")
        if self.connected and (
            isinstance(self.installation_id, bool)
            or not isinstance(self.installation_id, int)
            or self.installation_id < 1
            or isinstance(self.account_id, bool)
            or not isinstance(self.account_id, int)
            or self.account_id < 1
        ):
            raise DomainError("Connected GitHub accounts require verified stable identities.")
        if not self.connected and self.installation_id is not None:
            raise DomainError(
                "Disconnected source-control connections cannot retain installations."
            )
        if self.account_id is not None and (
            isinstance(self.account_id, bool)
            or not isinstance(self.account_id, int)
            or self.account_id < 1
        ):
            raise DomainError("GitHub account identity must be a positive stable identifier.")
        if (self.github_user_id is None) != (self.github_user_login is None):
            raise DomainError("Verified GitHub user ID and login must be stored together.")
        if self.github_user_id is not None and (
            isinstance(self.github_user_id, bool)
            or not isinstance(self.github_user_id, int)
            or self.github_user_id < 1
            or not isinstance(self.github_user_login, str)
            or not self.github_user_login.strip()
            or self.github_user_login != self.github_user_login.strip()
            or len(self.github_user_login) > 255
        ):
            raise DomainError("Verified GitHub user identity is invalid.")
        if (
            not isinstance(self.account_login, str)
            or not self.account_login.strip()
            or self.account_login != self.account_login.strip()
            or len(self.account_login) > 255
        ):
            raise DomainError("A source-control account login is required.")

    def disconnect(self) -> SourceControlConnection:
        if not self.connected:
            return self
        return replace(self, connected=False, installation_id=None)

    def reconnect(
        self,
        *,
        connected_by: UUID,
        installation_id: int,
        account_id: int,
        account_login: str,
        github_user_id: int | None = None,
        github_user_login: str | None = None,
    ) -> SourceControlConnection:
        if self.connected or not isinstance(connected_by, UUID):
            raise DomainError("Only a disconnected source-control connection can be reconnected.")
        return replace(
            self,
            connected=True,
            connected_by=connected_by,
            account_login=account_login,
            installation_id=installation_id,
            account_id=account_id,
            github_user_id=github_user_id,
            github_user_login=github_user_login,
        )

    def connect_repository(
        self,
        *,
        repository_id: UUID,
        provider_repository_id: str,
        slug: str,
        web_url: str,
        default_branch: str,
    ) -> ConnectedRepository:
        from hub.domain.source_control.repository import (
            ConnectedRepository,
            RepositorySlug,
        )

        if not self.connected:
            raise DomainError("A repository cannot be connected through a disconnected provider.")

        return ConnectedRepository(
            id=repository_id,
            project_id=self.project_id,
            connection_id=self.id,
            provider=self.provider,
            provider_repository_id=provider_repository_id,
            slug=RepositorySlug(slug),
            web_url=web_url,
            default_branch=default_branch,
        )
