"""Durable worker execution contract for accepted source preparations."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal, Protocol
from uuid import UUID

from ownlayer_contracts.source_control import (
    PrivateRepositoryCreationExecutionContext,
    SourceImportExecutionContext,
    SourceImportReviewRequest,
    SourceImportReviewResult,
    SourcePreparationExecutionContext,
)

SourceArchiveWarning = Literal[
    "environment_file",
    "private_key_or_certificate",
    "database_or_dump_file",
    "credential_named_file",
    "local_development_artifact",
    "repository_metadata",
    "ci_workflow",
]


@dataclass(frozen=True, slots=True)
class SourceArchiveFile:
    path: str
    size_bytes: int
    sha256: str
    warnings: tuple[SourceArchiveWarning, ...]


@dataclass(frozen=True, slots=True)
class SourceArchiveContent:
    path: str
    content: bytes = field(repr=False)
    executable: bool = False


@dataclass(frozen=True, slots=True)
class SourceArchiveInspection:
    sha256: str
    expanded_size_bytes: int
    files: tuple[SourceArchiveFile, ...]


class SourceArchiveInspector(Protocol):
    def inspect(self, archive: bytes) -> SourceArchiveInspection: ...

    def read_files(
        self, archive: bytes, paths: frozenset[str]
    ) -> tuple[SourceArchiveContent, ...]: ...


@dataclass(frozen=True, slots=True)
class GitHubInstallation:
    installation_id: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.installation_id, bool)
            or not isinstance(self.installation_id, int)
            or not 1 <= self.installation_id <= 9_223_372_036_854_775_807
        ):
            raise ValueError("GitHub App installation identity is invalid.")


@dataclass(frozen=True, slots=True)
class GitHubRepositoryExecutionContext:
    slug: str
    default_branch: str
    installation_id: int


@dataclass(frozen=True, slots=True)
class GitHubDeploymentEnvironment:
    id: UUID
    name: Literal["development", "production"]
    domain: str


@dataclass(frozen=True, slots=True)
class GitHubDeploymentExecutionContext(GitHubRepositoryExecutionContext):
    environment: GitHubDeploymentEnvironment
    configuration_commit_sha: str


class GitHubExecutionContextReader(ABC):
    @abstractmethod
    async def repository(
        self, *, project_id: UUID, repository_id: UUID
    ) -> GitHubRepositoryExecutionContext: ...

    @abstractmethod
    async def deployment(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        environment_id: UUID,
    ) -> GitHubDeploymentExecutionContext: ...


class ExternalSourceOperationExecution(ABC):
    """Fetch validated, one-operation execution inputs from the private Backend facade."""

    @abstractmethod
    async def load_creation(
        self, creation_id: UUID
    ) -> PrivateRepositoryCreationExecutionContext | None: ...

    @abstractmethod
    async def load_import(self, import_id: UUID) -> SourceImportExecutionContext | None: ...

    @abstractmethod
    async def review_import_files(
        self, request: SourceImportReviewRequest
    ) -> SourceImportReviewResult: ...

    @abstractmethod
    async def load_preparation(
        self, *, preparation_id: UUID, project_id: UUID, generation: int
    ) -> SourcePreparationExecutionContext | None: ...
