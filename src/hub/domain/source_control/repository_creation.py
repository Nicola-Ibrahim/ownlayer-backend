"""Durable lifecycle for a requested private GitHub repository."""

from dataclasses import dataclass, replace
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError


class RepositoryCreationStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class PrivateRepositoryCreation:
    id: UUID
    project_id: UUID
    connector_id: UUID
    requested_by: UUID
    installation_id: int
    account_login: str
    github_user_id: int
    github_user_login: str
    name: str
    description: str | None
    status: RepositoryCreationStatus = RepositoryCreationStatus.PENDING
    provider_repository_id: str | None = None
    slug: str | None = None
    web_url: str | None = None
    default_branch: str | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (self.id, self.project_id, self.connector_id, self.requested_by)
        ):
            raise DomainError("Private repository creation identities are invalid.")
        if not isinstance(self.status, RepositoryCreationStatus):
            raise DomainError("Private repository creation status is invalid.")
        if (
            type(self.installation_id) is not int
            or self.installation_id < 1
            or type(self.github_user_id) is not int
            or self.github_user_id < 1
            or not isinstance(self.account_login, str)
            or not self.account_login
            or not isinstance(self.github_user_login, str)
            or not self.github_user_login
        ):
            raise DomainError("Private repository creation provider authorization is invalid.")
        if not isinstance(self.name, str) or not self.name or len(self.name) > 100:
            raise DomainError("Private repository name is invalid.")
        if self.description is not None and (
            not isinstance(self.description, str) or len(self.description) > 290
        ):
            raise DomainError("Private repository description is invalid.")
        result = (
            self.provider_repository_id,
            self.slug,
            self.web_url,
            self.default_branch,
        )
        if self.status is RepositoryCreationStatus.SUCCEEDED and any(
            not isinstance(value, str) or not value for value in result
        ):
            raise DomainError("Private repository creation result is incomplete.")
        if self.status is not RepositoryCreationStatus.SUCCEEDED and any(
            value is not None for value in result
        ):
            raise DomainError("Incomplete private repository creation has provider details.")
        if (self.status is RepositoryCreationStatus.FAILED) != (self.error_code is not None):
            raise DomainError("Private repository failure details are incomplete.")
        if self.error_code is not None and (
            not isinstance(self.error_code, str)
            or len(self.error_code) > 80
            or not self.error_code.replace("_", "a").isalnum()
            or not self.error_code[0:1].islower()
        ):
            raise DomainError("Private repository failure code is invalid.")

    def succeed(
        self,
        *,
        provider_repository_id: str,
        slug: str,
        web_url: str,
        default_branch: str,
    ) -> "PrivateRepositoryCreation":
        result = (provider_repository_id, slug, web_url, default_branch)
        if any(not isinstance(value, str) or not value for value in result):
            raise DomainError("Private repository provider result is invalid.")
        if self.status is RepositoryCreationStatus.SUCCEEDED:
            if result == (
                self.provider_repository_id,
                self.slug,
                self.web_url,
                self.default_branch,
            ):
                return self
            raise DomainError("Private repository creation result cannot change.")
        if self.status is not RepositoryCreationStatus.PENDING:
            raise DomainError("Private repository creation is not pending.")
        return replace(
            self,
            status=RepositoryCreationStatus.SUCCEEDED,
            provider_repository_id=provider_repository_id,
            slug=slug,
            web_url=web_url,
            default_branch=default_branch,
        )

    def fail(self, *, error_code: str) -> "PrivateRepositoryCreation":
        if self.status is not RepositoryCreationStatus.PENDING:
            raise DomainError("Private repository creation is not pending.")
        return replace(self, status=RepositoryCreationStatus.FAILED, error_code=error_code)
