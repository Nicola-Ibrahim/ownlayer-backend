"""Authorize minimal GitHub context for existing Worker build/deployment operations."""

from typing import ClassVar, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.projects.environment import EnvironmentLifetime
from hub.domain.projects.project import Project
from hub.domain.source_control.connection import SourceControlConnection
from hub.domain.source_control.repository import ConnectedRepository
from ownlayer_contracts.github_access import (
    GitHubDeploymentEnvironmentContext,
    GitHubDeploymentExecutionContext,
    GitHubDeploymentExecutionRequest,
    GitHubRepositoryExecutionContext,
    GitHubRepositoryExecutionRequest,
)


class GetGitHubRepositoryExecutionContextCommand(
    BaseModel, Command[GitHubRepositoryExecutionContext]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.github_execution.repository_context", mode="internal"
    )
    request: GitHubRepositoryExecutionRequest


class GetGitHubDeploymentExecutionContextCommand(
    BaseModel, Command[GitHubDeploymentExecutionContext]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.github_execution.deployment_context", mode="internal"
    )
    request: GitHubDeploymentExecutionRequest


class _GitHubExecutionContextReader:
    def __init__(
        self,
        projects: ProjectRepository,
        repositories: ConnectedRepositoryStore,
        connections: SourceControlConnectionRepository,
    ) -> None:
        self._projects = projects
        self._repositories = repositories
        self._connections = connections

    async def _repository(
        self, project_id: UUID, repository_id: UUID
    ) -> tuple[Project, ConnectedRepository, SourceControlConnection]:
        project = await self._projects.get(project_id)
        repository = await self._repositories.get_repository_state(
            project_id=project_id, repository_id=repository_id
        )
        if (
            project is None
            or repository is None
            or not repository.connected
            or repository.provider.value != "github"
        ):
            raise _unavailable()
        connection = await self._connections.get_source_control_connection(
            project_id=project_id, connector_id=repository.connection_id
        )
        if (
            connection is None
            or not connection.connected
            or connection.provider.value != "github"
            or connection.installation_id is None
        ):
            raise _unavailable()
        return project, repository, connection


@command_handler(GetGitHubRepositoryExecutionContextCommand)
class GetGitHubRepositoryExecutionContextHandler(_GitHubExecutionContextReader):
    async def execute(
        self, command: GetGitHubRepositoryExecutionContextCommand
    ) -> GitHubRepositoryExecutionContext:
        request = command.request
        _, repository, connection = await self._repository(
            request.project_id, request.repository_id
        )
        assert connection.installation_id is not None
        return GitHubRepositoryExecutionContext(
            slug=repository.slug.value,
            default_branch=repository.default_branch,
            installation_id=connection.installation_id,
        )


@command_handler(GetGitHubDeploymentExecutionContextCommand)
class GetGitHubDeploymentExecutionContextHandler(_GitHubExecutionContextReader):
    def __init__(
        self,
        projects: ProjectRepository,
        repositories: ConnectedRepositoryStore,
        connections: SourceControlConnectionRepository,
        onboardings: ProjectOnboardingRepository,
        services: ServiceRepository,
    ) -> None:
        super().__init__(projects, repositories, connections)
        self._onboardings = onboardings
        self._services = services

    async def execute(
        self, command: GetGitHubDeploymentExecutionContextCommand
    ) -> GitHubDeploymentExecutionContext:
        request = command.request
        project, repository, connection = await self._repository(
            request.project_id, request.repository_id
        )
        environment = next(
            (item for item in project.environments if item.id == request.environment_id), None
        )
        onboarding = await self._onboardings.get(project_id=project.id)
        service = (
            None
            if onboarding is None or onboarding.parameters is None
            else await self._services.get(
                project_id=project.id,
                service_id=onboarding.parameters.service_id,
            )
        )
        expected_servers = (
            {}
            if onboarding is None or onboarding.parameters is None
            else {
                onboarding.parameters.development_environment_id: (
                    "development",
                    onboarding.parameters.development_server_id,
                ),
                onboarding.parameters.production_environment_id: (
                    "production",
                    onboarding.parameters.production_server_id,
                ),
            }
        )
        expected_environment = expected_servers.get(request.environment_id)
        if (
            service is None
            or service.source_repository_id != request.repository_id
            or environment is None
            or environment.lifetime is not EnvironmentLifetime.PERSISTENT
            or environment.customer_server_id is None
            or environment.domain is None
            or expected_environment is None
            or environment.name.value != expected_environment[0]
            or environment.customer_server_id != expected_environment[1]
            or onboarding is None
            or onboarding.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURED
            or onboarding.configuration_head_commit_sha is None
        ):
            raise _unavailable()
        assert connection.installation_id is not None
        return GitHubDeploymentExecutionContext(
            slug=repository.slug.value,
            default_branch=repository.default_branch,
            installation_id=connection.installation_id,
            environment=GitHubDeploymentEnvironmentContext(
                environment_id=environment.id,
                name=cast(Literal["development", "production"], environment.name.value),
                domain=environment.domain.value,
            ),
            configuration_commit_sha=onboarding.configuration_head_commit_sha,
        )


def _unavailable() -> HubApplicationError:
    return HubApplicationError(
        "github_execution_context_unavailable",
        "GitHub execution authorization is unavailable",
        kind="conflict",
    )
