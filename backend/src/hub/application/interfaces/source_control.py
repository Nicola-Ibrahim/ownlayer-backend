"""Application persistence and provider ports for repository integrations."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.domain.source_control.connection import SourceControlConnection
from hub.domain.source_control.repository import ConnectedRepository
from hub.domain.source_control.repository_access import RepositoryAccess
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus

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


__all__ = [
    "SourceArchiveContent",
    "SourceArchiveFile",
    "SourceArchiveInspection",
    "SourceArchiveInspector",
    "SourceArchiveWarning",
]

if TYPE_CHECKING:
    from hub.application.source_control.connections.list_source_control_connections import (
        ListSourceControlConnectionsResult,
    )
    from hub.application.source_control.repositories.get_repository import GetRepositoryResult
    from hub.application.source_control.repositories.list_repositories import (
        ListRepositoriesResult,
    )
    from hub.application.source_control.repositories.list_repository_members import (
        ListRepositoryMembersResult,
    )
    from identity.application.authentication.session_validation import AuthenticatedPrincipal

MAX_SOURCE_ARCHIVE_BYTES = 50_000_000
MAX_SOURCE_IMPORT_CONTENT_BYTES = 50_000_000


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
            or self.installation_id < 1
            or self.installation_id > 9_223_372_036_854_775_807
        ):
            raise ValueError("GitHub App installation identity is invalid.")


@dataclass(frozen=True, slots=True)
class GitHubInstallationAccount:
    installation_id: int
    account_id: int
    login: str
    suspended: bool
    account_type: Literal["User", "Organization"]


@dataclass(frozen=True, slots=True)
class GitHubAuthorizedUser:
    user_id: int
    login: str

    def __post_init__(self) -> None:
        if (
            isinstance(self.user_id, bool)
            or not isinstance(self.user_id, int)
            or self.user_id < 1
            or not isinstance(self.login, str)
            or not self.login.strip()
            or self.login != self.login.strip()
            or len(self.login) > 255
        ):
            raise ValueError("GitHub authorized user identity is invalid.")


@dataclass(frozen=True, slots=True)
class GitHubConnectionAttempt:
    state_digest: str
    project_id: UUID
    user_id: UUID
    session_id: UUID
    pkce_challenge: str
    status: Literal["install", "authorize", "verifying_installation", "verifying_user", "rejected"]
    expires_at: datetime
    installation_id: int | None = None
    account_id: int | None = None
    account_login: str | None = None


class GitHubAuthorizationSettings(Protocol):
    github_app_slug: str | None
    github_client_id: str | None
    github_callback_url: str | None


@dataclass(frozen=True, slots=True)
class RepositoryProviderContext:
    repository_slug: str
    repository_connected: bool
    connector_connected: bool | None
    installation_id: int | None


@dataclass(frozen=True, slots=True)
class RepositoryProviderAccess:
    slug: str
    installation: GitHubInstallation


@dataclass(frozen=True, slots=True)
class GitHubAvailableRepositoryPage:
    repositories: tuple[GitHubRepository, ...]
    has_more: bool
    next_offset: int | None


class GitHubRepository(BaseModel):
    """Validated repository information returned by GitHub's API."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    private: bool
    description: str | None = None


class GitHubAuthorizationAttemptStore(ABC):
    @abstractmethod
    async def add_connection_attempt(self, attempt: GitHubConnectionAttempt) -> None: ...
    @abstractmethod
    async def get_connection_attempt(self, state_digest: str) -> GitHubConnectionAttempt | None: ...
    @abstractmethod
    async def update_connection_attempt(self, attempt: GitHubConnectionAttempt) -> None: ...
    @abstractmethod
    async def complete_connection_attempt(self, state_digest: str) -> None: ...


class GitHubAuthorizationPersistence(Protocol):
    """Perform one narrowly scoped OAuth persistence operation per transaction."""

    async def load_attempt(
        self,
        principal: AuthenticatedPrincipal,
        *,
        project_id: UUID,
        state: str,
        now: datetime,
    ) -> GitHubConnectionAttempt: ...

    async def transition_attempt(
        self,
        principal: AuthenticatedPrincipal,
        *,
        project_id: UUID,
        state: str,
        now: datetime,
        expected_status: str,
        attempt: GitHubConnectionAttempt,
    ) -> GitHubConnectionAttempt: ...

    async def complete_attempt(
        self,
        principal: AuthenticatedPrincipal,
        *,
        project_id: UUID,
        state: str,
        now: datetime,
        state_digest: str,
    ) -> None: ...

    async def get_connection_by_account(
        self,
        *,
        project_id: UUID,
        provider: str,
        account_id: int,
        account_login: str,
    ) -> SourceControlConnection | None: ...

    async def persist_authorized_connection(
        self,
        principal: AuthenticatedPrincipal,
        *,
        project_id: UUID,
        state: str,
        now: datetime,
        integration: SourceControlConnection,
    ) -> bool: ...


class SourceControlConnectionRepository(ABC):
    @abstractmethod
    async def connect_source_control(
        self, *, integration: SourceControlConnection, now: datetime
    ) -> bool: ...
    @abstractmethod
    async def get_connection_by_account(
        self, *, project_id: UUID, provider: str, account_id: int, account_login: str
    ) -> SourceControlConnection | None: ...
    @abstractmethod
    async def disconnect_source_control(self, integration: SourceControlConnection) -> bool: ...
    @abstractmethod
    async def get_source_control_connection(
        self, *, project_id: UUID, connector_id: UUID, for_update: bool = False
    ) -> SourceControlConnection | None: ...


class ConnectedRepositoryStore(ABC):
    @abstractmethod
    async def list_repositories_for_connector(
        self, *, project_id: UUID, connector_id: UUID, for_update: bool = False
    ) -> tuple[ConnectedRepository, ...]: ...
    @abstractmethod
    async def connect_repository(self, repository: ConnectedRepository) -> bool: ...
    @abstractmethod
    async def get_repository_state(
        self, *, project_id: UUID, repository_id: UUID
    ) -> ConnectedRepository | None: ...
    @abstractmethod
    async def get_repository_by_provider_id(
        self, *, project_id: UUID, connector_id: UUID, provider_repository_id: str
    ) -> ConnectedRepository | None: ...
    @abstractmethod
    async def connected_provider_repository_ids(
        self, *, project_id: UUID, connector_id: UUID
    ) -> frozenset[str]: ...
    @abstractmethod
    async def find_repositories_by_provider_id(
        self, *, provider_repository_id: str
    ) -> tuple[ConnectedRepository, ...]: ...
    @abstractmethod
    async def save_repository(self, repository: ConnectedRepository) -> bool: ...
    @abstractmethod
    async def revoke_all_repository_access(
        self, *, project_id: UUID, repository_id: UUID
    ) -> None: ...
    @abstractmethod
    async def grant_repository_access(self, access: RepositoryAccess) -> None: ...
    @abstractmethod
    async def revoke_repository_access(
        self, *, project_id: UUID, repository_id: UUID, user_id: UUID
    ) -> None: ...


class PrivateRepositoryCreationRepository(ABC):
    @abstractmethod
    async def get(self, creation_id: UUID) -> PrivateRepositoryCreation | None: ...

    @abstractmethod
    async def get_active(
        self, *, project_id: UUID, connector_id: UUID, name: str
    ) -> PrivateRepositoryCreation | None: ...

    @abstractmethod
    async def get_latest(
        self, *, project_id: UUID, connector_id: UUID, name: str
    ) -> PrivateRepositoryCreation | None: ...

    @abstractmethod
    async def add(self, creation: PrivateRepositoryCreation) -> bool: ...

    @abstractmethod
    async def save(
        self, creation: PrivateRepositoryCreation, *, expected: RepositoryCreationStatus
    ) -> bool: ...


class SourceImportRepository(ABC):
    @abstractmethod
    async def get(self, import_id: UUID) -> SourceImport | None: ...

    @abstractmethod
    async def get_with_archive(self, import_id: UUID) -> tuple[SourceImport, bytes] | None: ...

    @abstractmethod
    async def add(self, source_import: SourceImport, *, archive: bytes) -> bool: ...

    @abstractmethod
    async def save(self, source_import: SourceImport, *, expected: SourceImportStatus) -> bool: ...


class SourceControlQueries(ABC):
    """CQRS read contract for source-control connection and repository views."""

    @abstractmethod
    async def get_repository_provider_context(
        self, *, project_id: UUID, repository_id: UUID
    ) -> RepositoryProviderContext | None: ...

    @abstractmethod
    async def list_source_control_connections(
        self,
        *,
        project_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> ListSourceControlConnectionsResult: ...

    @abstractmethod
    async def get_repository(
        self, *, project_id: UUID, repository_id: UUID
    ) -> GetRepositoryResult | None: ...

    @abstractmethod
    async def list_repositories(
        self,
        *,
        project_id: UUID,
        user_id: UUID,
        visibility: Literal["all", "assigned"],
        after: UUID | None,
        limit: int,
    ) -> ListRepositoriesResult: ...

    @abstractmethod
    async def list_repository_members(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        after: UUID | None,
        limit: int,
    ) -> ListRepositoryMembersResult | None: ...


class GitHubAuthorizationProvider(Protocol):
    async def verify_installation(self, installation_id: int) -> GitHubInstallationAccount: ...
    async def verify_authorized_installation(
        self, *, code: str, verifier: str, installation_id: int
    ) -> GitHubAuthorizedUser | None: ...
    async def has_repository_write_access(
        self,
        installation: GitHubInstallation,
        repository: str,
        user_id: int,
        username: str,
    ) -> bool: ...


class GitHubRepositoryProvider(Protocol):
    async def get_repository(
        self, installation: GitHubInstallation, provider_repository_id: str
    ) -> GitHubRepository | None: ...

    async def list_available_repositories(
        self,
        installation: GitHubInstallation,
        *,
        github_user_id: int,
        github_user_login: str,
        connected_provider_repository_ids: frozenset[str],
        offset: int,
        limit: int,
    ) -> GitHubAvailableRepositoryPage: ...


class GitHubSourceProvider(Protocol):
    async def resolve_commit(
        self, credential: GitHubInstallation, repository: str, ref: str
    ) -> GitHubCommit: ...


class GitHubRepositoryReader(Protocol):
    async def list_branches(
        self,
        credential: GitHubInstallation,
        repository: str,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubBranch, ...]: ...

    async def list_pull_requests(
        self,
        credential: GitHubInstallation,
        repository: str,
        state: str,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubPullRequest, ...]: ...

    async def get_pull_request(
        self, credential: GitHubInstallation, repository: str, number: int
    ) -> GitHubPullRequest: ...

    async def get_pull_request_review_status(
        self, credential: GitHubInstallation, repository: str, number: int
    ) -> GitHubPullRequestReviewStatus: ...


class GitHubWorkflowReader(Protocol):
    async def list_workflows(
        self,
        credential: GitHubInstallation,
        repository: str,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubWorkflow, ...]: ...

    async def list_workflow_runs(
        self,
        credential: GitHubInstallation,
        repository: str,
        workflow_id: str | None,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubWorkflowRun, ...]: ...

    async def get_workflow_run(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> GitHubWorkflowRun: ...

    async def get_workflow_logs(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> tuple[tuple[str, str], ...]: ...


class GitHubDeploymentReader(Protocol):
    async def list_deployments(
        self,
        credential: GitHubInstallation,
        repository: str,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubDeployment, ...]: ...

    async def get_deployment(
        self, credential: GitHubInstallation, repository: str, deployment_id: str
    ) -> GitHubDeployment: ...


if TYPE_CHECKING:
    from hub.application.interfaces.delivery import (
        GitHubBranch,
        GitHubCommit,
        GitHubDeployment,
        GitHubPullRequest,
        GitHubPullRequestReviewStatus,
        GitHubWorkflow,
        GitHubWorkflowRun,
    )
