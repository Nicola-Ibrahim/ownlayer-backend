"""Durable worker execution contract for accepted source preparations."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from hub.domain.projects.environment import Environment
from hub.domain.source_control.connection import SourceControlConnection
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.domain.source_control.repository_creation import PrivateRepositoryCreation
from hub.domain.source_control.source_import import SourceImport
from hub.domain.source_control.source_preparation import SourcePreparation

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
class GitHubDeploymentExecutionContext(GitHubRepositoryExecutionContext):
    environment: Environment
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


@dataclass(frozen=True, slots=True)
class PrivateRepositoryCreationContext:
    operation: PrivateRepositoryCreation
    connection: SourceControlConnection | None


@dataclass(frozen=True, slots=True)
class SourceImportContext:
    operation: SourceImport
    archive: bytes
    connection: SourceControlConnection | None


class ExternalSourceOperationExecution(ABC):
    @abstractmethod
    async def load_creation(self, creation_id: UUID) -> PrivateRepositoryCreationContext | None: ...

    @abstractmethod
    async def complete_creation(
        self,
        *,
        expected: PrivateRepositoryCreation,
        completed: PrivateRepositoryCreation,
        candidate: ConnectedRepository,
    ) -> bool: ...

    @abstractmethod
    async def fail_creation(
        self, *, expected: PrivateRepositoryCreation, failed: PrivateRepositoryCreation
    ) -> bool: ...

    @abstractmethod
    async def load_import(self, import_id: UUID) -> SourceImportContext | None: ...

    @abstractmethod
    async def complete_import(
        self,
        *,
        expected: SourceImport,
        completed: SourceImport,
        candidate: ConnectedRepository,
    ) -> bool: ...

    @abstractmethod
    async def fail_import(self, *, expected: SourceImport, failed: SourceImport) -> bool: ...


@dataclass(frozen=True, slots=True)
class SourcePreparationClaim:
    preparation: SourcePreparation
    claim_token: UUID
    repository: RepositorySlug | None
    credential: GitHubInstallation | None
    unavailable_code: str | None = None


class SourcePreparationExecutionRepository(ABC):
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
