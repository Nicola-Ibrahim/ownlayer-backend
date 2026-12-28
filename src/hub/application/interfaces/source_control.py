"""Application persistence and provider ports for repository integrations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.source_control.connection import SourceControlConnection
from hub.domain.source_control.repository import ConnectedRepository
from hub.domain.source_control.repository_access import RepositoryAccess
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus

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
    from identity.contracts import AuthenticatedPrincipal

MAX_SOURCE_ARCHIVE_BYTES = 50_000_000
MAX_SOURCE_IMPORT_CONTENT_BYTES = 50_000_000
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


@dataclass(frozen=True, slots=True)
class GitHubEnvironmentSecret:
    name: str
    value: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.name, str)
            or not self.name.isascii()
            or not self.name.replace("_", "A").isalnum()
            or not self.name[0:1].isalpha()
            or self.name.upper() != self.name
            or len(self.name) > 100
            or not isinstance(self.value, str)
            or not self.value
            or "\x00" in self.value
        ):
            raise ValueError("GitHub environment secret is invalid.")


@dataclass(frozen=True, slots=True)
class GitHubDeploymentEnvironment:
    name: Literal["development", "production"]
    secrets: tuple[GitHubEnvironmentSecret, ...] = field(repr=False)
    required_reviewer_ids: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if (
            self.name not in {"development", "production"}
            or not isinstance(self.secrets, tuple)
            or not self.secrets
            or any(not isinstance(item, GitHubEnvironmentSecret) for item in self.secrets)
            or len({item.name for item in self.secrets}) != len(self.secrets)
            or not isinstance(self.required_reviewer_ids, tuple)
            or len(self.required_reviewer_ids) > 6
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value < 1
                for value in self.required_reviewer_ids
            )
            or len(set(self.required_reviewer_ids)) != len(self.required_reviewer_ids)
            or (self.name == "production" and not self.required_reviewer_ids)
        ):
            raise ValueError("GitHub deployment environment configuration is invalid.")


class GitHubRepository(BaseModel):
    """Validated repository information returned by GitHub's API."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    private: bool
    description: str | None = None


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


class SourceArchiveInspector(ABC):
    @abstractmethod
    def inspect(self, archive: bytes) -> SourceArchiveInspection: ...

    @abstractmethod
    def read_files(
        self, archive: bytes, paths: frozenset[str]
    ) -> tuple[SourceArchiveContent, ...]: ...


class GitHubAuthorizationAttemptStore(ABC):
    @abstractmethod
    async def add_connection_attempt(self, attempt: GitHubConnectionAttempt) -> None: ...
    @abstractmethod
    async def get_connection_attempt(self, state_digest: str) -> GitHubConnectionAttempt | None: ...
    @abstractmethod
    async def update_connection_attempt(self, attempt: GitHubConnectionAttempt) -> None: ...
    @abstractmethod
    async def complete_connection_attempt(self, state_digest: str) -> None: ...


class GitHubAuthorizationAccess(Protocol):
    """Use GitHub authorization state through fresh ACTION transactions."""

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


class ConnectedRepositoryRepository(ABC):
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

    async def list_repositories(
        self,
        installation: GitHubInstallation,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubRepository, ...]: ...

    async def create_private_repository(
        self,
        credential: GitHubInstallation,
        account: str,
        name: str,
        description: str | None,
        *,
        operation_id: UUID,
    ) -> GitHubRepository: ...

    async def import_private_repository(
        self,
        credential: GitHubInstallation,
        *,
        account: str,
        name: str,
        description: str | None,
        import_id: UUID,
        archive_sha256: str,
        files: tuple[SourceArchiveContent, ...],
    ) -> GitHubRepository: ...


class GitHubConfigurationProvider(Protocol):
    async def create_configuration_pull_request(
        self,
        credential: GitHubInstallation,
        *,
        repository: str,
        default_branch: str,
        branch: str,
        title: str,
        body: str,
        files: tuple[SourceArchiveContent, ...],
    ) -> GitHubPullRequest: ...


class GitHubSourceProvider(Protocol):
    async def resolve_commit(
        self, credential: GitHubInstallation, repository: str, ref: str
    ) -> GitHubCommit: ...

    async def get_source_archive(
        self, credential: GitHubInstallation, repository: str, revision: SourceRevision
    ) -> GitHubSourceArchive: ...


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


class GitHubWorkflowExecutor(Protocol):
    async def trigger_workflow(
        self,
        credential: GitHubInstallation,
        repository: str,
        workflow_id: str,
        branch: str,
        inputs: dict[str, str],
    ) -> str | None: ...

    async def cancel_workflow(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> None: ...


class GitHubDeploymentEnvironmentProvider(Protocol):
    async def configure_deployment_environment(
        self,
        credential: GitHubInstallation,
        repository: str,
        environment: GitHubDeploymentEnvironment,
    ) -> None: ...

    async def delete_deployment_environment_secret(
        self,
        credential: GitHubInstallation,
        repository: str,
        environment: str,
        secret_name: str,
    ) -> None: ...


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


class GitHubCustomerWorkflowProvider(
    GitHubWorkflowExecutor, GitHubWorkflowReader, GitHubDeploymentReader, Protocol
):
    """Provider surface used by the customer workflow worker adapters."""


if TYPE_CHECKING:
    from hub.application.interfaces.delivery import (
        GitHubBranch,
        GitHubCommit,
        GitHubDeployment,
        GitHubPullRequest,
        GitHubPullRequestReviewStatus,
        GitHubSourceArchive,
        GitHubWorkflow,
        GitHubWorkflowRun,
    )
