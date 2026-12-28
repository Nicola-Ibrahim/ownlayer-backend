"""Durable lifecycle and validated inputs for importing a reviewed source archive."""

import re
from dataclasses import dataclass, replace
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError


class SourceImportStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class SourceImport:
    id: UUID
    project_id: UUID
    connector_id: UUID
    requested_by: UUID
    installation_id: int
    account_login: str
    github_user_id: int
    github_user_login: str
    archive_sha256: str
    repository_name: str
    description: str | None
    exclude_paths: tuple[str, ...]
    approved_warning_paths: tuple[str, ...]
    status: SourceImportStatus = SourceImportStatus.PENDING
    repository_id: UUID | None = None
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
            raise DomainError("Source import identities are invalid.")
        if not re.fullmatch(r"[0-9a-f]{64}", self.archive_sha256):
            raise DomainError("Source import archive digest is invalid.")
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
            raise DomainError("Source import provider authorization is invalid.")
        if not isinstance(self.repository_name, str) or not self.repository_name:
            raise DomainError("Source import repository name is invalid.")
        if not isinstance(self.exclude_paths, tuple) or not isinstance(
            self.approved_warning_paths, tuple
        ):
            raise DomainError("Source import review decisions are invalid.")
        if len(set(self.exclude_paths)) != len(self.exclude_paths) or len(
            set(self.approved_warning_paths)
        ) != len(self.approved_warning_paths):
            raise DomainError("Source import review decisions contain duplicates.")
        if not isinstance(self.status, SourceImportStatus):
            raise DomainError("Source import status is invalid.")
        result = (
            self.repository_id,
            self.provider_repository_id,
            self.slug,
            self.web_url,
            self.default_branch,
        )
        if self.status is SourceImportStatus.SUCCEEDED and (
            not isinstance(self.repository_id, UUID)
            or any(not isinstance(value, str) or not value for value in result[1:])
        ):
            raise DomainError("Source import result is incomplete.")
        if self.status is not SourceImportStatus.SUCCEEDED and any(
            value is not None for value in result
        ):
            raise DomainError("Incomplete source import has repository details.")
        if (self.status is SourceImportStatus.FAILED) != (self.error_code is not None):
            raise DomainError("Source import failure details are incomplete.")

    def succeed(
        self,
        *,
        repository_id: UUID,
        provider_repository_id: str,
        slug: str,
        web_url: str,
        default_branch: str,
    ) -> "SourceImport":
        if self.status is SourceImportStatus.SUCCEEDED:
            return self
        if self.status is not SourceImportStatus.PENDING or not isinstance(repository_id, UUID):
            raise DomainError("Source import is not pending.")
        return replace(
            self,
            status=SourceImportStatus.SUCCEEDED,
            repository_id=repository_id,
            provider_repository_id=provider_repository_id,
            slug=slug,
            web_url=web_url,
            default_branch=default_branch,
        )

    def fail(self, *, error_code: str) -> "SourceImport":
        if self.status is not SourceImportStatus.PENDING or not re.fullmatch(
            r"[a-z][a-z0-9_]{0,79}", error_code
        ):
            raise DomainError("Source import cannot be failed with this error.")
        return replace(self, status=SourceImportStatus.FAILED, error_code=error_code)
