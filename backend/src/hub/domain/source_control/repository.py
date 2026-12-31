"""A project-owned source-code repository linked through a GitHub connection."""

import re
from dataclasses import dataclass, replace
from urllib.parse import urlsplit
from uuid import UUID

from hub.domain.errors import DomainError
from hub.domain.projects.membership import ProjectMembership
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.repository_access import RepositoryAccess, RepositoryRole

_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}\Z")


@dataclass(frozen=True, slots=True)
class RepositorySlug:
    value: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.value, str)
            or not _REPOSITORY.fullmatch(self.value)
            or ".." in self.value
        ):
            raise DomainError("ConnectedRepository identity is invalid.")
        object.__setattr__(self, "value", self.value.casefold())

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class ConnectedRepository:
    id: UUID
    project_id: UUID
    connection_id: UUID
    provider: SourceControlProvider
    provider_repository_id: str
    slug: RepositorySlug
    web_url: str
    default_branch: str
    connected: bool = True

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, UUID)
            or not isinstance(self.project_id, UUID)
            or not isinstance(self.connection_id, UUID)
        ):
            raise DomainError("ConnectedRepository identities must be UUIDs.")
        if not isinstance(self.provider, SourceControlProvider):
            raise DomainError("ConnectedRepository provider is unsupported.")
        if not isinstance(self.slug, RepositorySlug):
            raise DomainError("ConnectedRepository slug is invalid.")
        if not isinstance(self.connected, bool):
            raise DomainError("ConnectedRepository lifecycle state is invalid.")
        if (
            not isinstance(self.provider_repository_id, str)
            or not self.provider_repository_id.strip()
            or len(self.provider_repository_id) > 255
            or self.provider_repository_id != self.provider_repository_id.strip()
            or any(
                character.isspace() or ord(character) < 32 or ord(character) == 127
                for character in self.provider_repository_id
            )
        ):
            raise DomainError("SourceControlProvider repository identity is required.")
        if not isinstance(self.web_url, str):
            raise DomainError("ConnectedRepository URL must be an absolute HTTPS URL.")
        try:
            url = urlsplit(self.web_url)
            hostname = url.hostname
            port = url.port
        except ValueError as error:
            raise DomainError(
                "ConnectedRepository URL must be a valid absolute HTTPS URL."
            ) from error
        if (
            url.scheme != "https"
            or not hostname
            or url.username is not None
            or url.password is not None
            or port is not None
            or url.query
            or url.fragment
            or len(self.web_url) > 500
        ):
            raise DomainError(
                "ConnectedRepository URL must be an absolute HTTPS URL without credentials."
            )
        if self.provider is SourceControlProvider.GITHUB and hostname.casefold() != "github.com":
            raise DomainError("GitHub repositories must use the GitHub host.")
        if (
            self.provider is SourceControlProvider.GITHUB
            and url.path.strip("/").casefold() != self.slug.value
        ):
            raise DomainError("ConnectedRepository URL must identify the repository slug.")
        if (
            not isinstance(self.default_branch, str)
            or not self.default_branch.strip()
            or len(self.default_branch) > 255
        ):
            raise DomainError("ConnectedRepository default branch is invalid.")

    def disconnect(self) -> ConnectedRepository:
        if not self.connected:
            return self
        return replace(self, connected=False)

    def reconnect(self, latest: ConnectedRepository) -> ConnectedRepository:
        if self.connected:
            raise DomainError("Only a disconnected repository can be reconnected.")
        if (
            not isinstance(latest, ConnectedRepository)
            or not latest.connected
            or self.project_id != latest.project_id
            or self.connection_id != latest.connection_id
            or self.provider is not latest.provider
            or self.provider_repository_id != latest.provider_repository_id
        ):
            raise DomainError("ConnectedRepository ownership cannot change during reconnection.")
        return replace(latest, id=self.id)

    def grant_access(
        self, *, membership: ProjectMembership, role: RepositoryRole
    ) -> RepositoryAccess:
        if not isinstance(membership, ProjectMembership):
            raise DomainError("ConnectedRepository access requires a valid project membership.")
        if not self.connected:
            raise DomainError(
                "ConnectedRepository access cannot be granted to a disconnected repository."
            )
        if membership.project_id != self.project_id:
            raise DomainError(
                "ConnectedRepository access requires membership in the owning project."
            )
        if not isinstance(role, RepositoryRole):
            raise DomainError("ConnectedRepository role is invalid.")
        return RepositoryAccess(self.project_id, self.id, membership.user_id, role)
