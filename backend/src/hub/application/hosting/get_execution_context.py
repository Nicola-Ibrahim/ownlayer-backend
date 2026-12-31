"""Authorize minimal Worker inputs for accepted hosting provider operations."""

from typing import ClassVar, Literal, cast

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
)
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    SourceControlConnectionRepository,
)
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from hub.domain.infrastructure.server import DEPLOYMENT_SSH_USERNAME, CustomerServerStatus
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.projects.environment import EnvironmentLifetime
from hub.domain.projects.project import Project
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository
from hub.domain.source_control.source_preparation import SourceInspection
from ownlayer_contracts.hosting import (
    HostingBlueprintParametersContext,
    HostingConfigurationPublicationExecutionContext,
    HostingDatabaseDependency,
    HostingDeliveryConfigurationExecutionContext,
    HostingDeliveryEnvironmentContext,
    HostingDeliveryServerContext,
    HostingDeploymentSpecification,
    HostingDisconnectionExecutionContext,
    HostingExecutionContextRequest,
    HostingHealthCheck,
    HostingRuntimeVariable,
    HostingServiceContext,
)
from ownlayer_contracts.source_control import SourcePreparationObservation


class GetHostingConfigurationPublicationContextCommand(
    BaseModel, Command[HostingConfigurationPublicationExecutionContext]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="hosting.configuration.publication.context", mode="internal"
    )
    request: HostingExecutionContextRequest


class GetHostingDeliveryConfigurationContextCommand(
    BaseModel, Command[HostingDeliveryConfigurationExecutionContext]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="hosting.delivery.configuration.context", mode="internal"
    )
    request: HostingExecutionContextRequest


class GetHostingDisconnectionContextCommand(
    BaseModel, Command[HostingDisconnectionExecutionContext]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="hosting.delivery.disconnection.context", mode="internal"
    )
    request: HostingExecutionContextRequest


class _HostingContextReader:
    def __init__(
        self,
        onboardings: ProjectOnboardingRepository,
        projects: ProjectRepository,
        services: ServiceRepository,
        repositories: ConnectedRepositoryStore,
        connections: SourceControlConnectionRepository,
        preparations: SourcePreparationRepository,
        servers: CustomerVpsRepository,
        server_configurations: ServerConfigurationRepository,
    ) -> None:
        self.onboardings = onboardings
        self.projects = projects
        self.services = services
        self.repositories = repositories
        self.connections = connections
        self.preparations = preparations
        self.servers = servers
        self.server_configurations = server_configurations

    async def _accepted(self, request: HostingExecutionContextRequest) -> ProjectOnboarding:
        onboarding = await self.onboardings.get(project_id=request.project_id)
        if onboarding is None or onboarding.revision != request.revision:
            raise _unavailable()
        return onboarding

    async def _repository_access(
        self, onboarding: ProjectOnboarding
    ) -> tuple[Project, Service, ConnectedRepository, SourceControlConnection]:
        if onboarding.parameters is None:
            raise _unavailable()
        project = await self.projects.get(onboarding.project_id)
        service = await self.services.get(
            project_id=onboarding.project_id, service_id=onboarding.parameters.service_id
        )
        if project is None or service is None:
            raise _unavailable()
        repository = await self.repositories.get_repository_state(
            project_id=project.id, repository_id=service.source_repository_id
        )
        if (
            repository is None
            or not repository.connected
            or repository.provider is not SourceControlProvider.GITHUB
        ):
            raise _unavailable()
        connection = await self.connections.get_source_control_connection(
            project_id=project.id, connector_id=repository.connection_id
        )
        if not _github_connection(connection):
            raise _unavailable()
        assert connection is not None and connection.installation_id is not None
        return project, service, repository, connection


@command_handler(GetHostingConfigurationPublicationContextCommand)
class GetHostingConfigurationPublicationContextHandler(_HostingContextReader):
    async def execute(
        self, command: GetHostingConfigurationPublicationContextCommand
    ) -> HostingConfigurationPublicationExecutionContext:
        request = command.request
        onboarding = await self._accepted(request)
        if (
            onboarding.stage is not ProjectOnboardingStage.CONFIGURATION_PUBLISHING
            or onboarding.parameters is None
            or onboarding.blueprint is None
            or onboarding.source_preparation_id is None
            or onboarding.source_commit_sha is None
        ):
            raise _unavailable()
        project, service, repository, connection = await self._repository_access(onboarding)
        parameters = onboarding.parameters
        if (
            parameters.service_configuration_revision is None
            or service.configuration_revision != parameters.service_configuration_revision
        ):
            raise _unavailable()
        preparation = await self.preparations.get(
            project_id=project.id, preparation_id=onboarding.source_preparation_id
        )
        if (
            preparation is None
            or preparation.result is None
            or preparation.result.source_revision.commit_sha != onboarding.source_commit_sha
        ):
            raise _unavailable()
        specification = service.specification
        if any(item.kind != "postgres" for item in specification.dependencies):
            raise _unavailable()
        assert connection.installation_id is not None
        return HostingConfigurationPublicationExecutionContext(
            project_id=project.id,
            revision=onboarding.revision,
            blueprint_id=onboarding.blueprint.id,
            blueprint_version=onboarding.blueprint.version,
            parameters=HostingBlueprintParametersContext(
                service_id=parameters.service_id,
                development_environment_id=parameters.development_environment_id,
                production_environment_id=parameters.production_environment_id,
                development_server_id=parameters.development_server_id,
                production_server_id=parameters.production_server_id,
                development_domain=parameters.development_domain,
                production_domain=parameters.production_domain,
                development_host_key_fingerprint=parameters.development_host_key_fingerprint,
                production_host_key_fingerprint=parameters.production_host_key_fingerprint,
                service_configuration_revision=parameters.service_configuration_revision,
            ),
            service=HostingServiceContext(
                service_id=service.id,
                source_repository_id=service.source_repository_id,
                configuration_revision=service.configuration_revision,
                specification=HostingDeploymentSpecification(
                    service_name=specification.service_name,
                    dockerfile=specification.dockerfile,
                    build_context=specification.build_context,
                    port=specification.port,
                    health_check=HostingHealthCheck(
                        path=specification.health_check.path,
                        timeout_seconds=specification.health_check.timeout_seconds,
                    ),
                    dependencies=tuple(
                        HostingDatabaseDependency(
                            kind=cast(Literal["postgres"], item.kind), version=item.version
                        )
                        for item in specification.dependencies
                    ),
                    environment=tuple(
                        HostingRuntimeVariable(
                            name=item.name,
                            public_value=item.public_value,
                            secret_configured=item.secret_reference is not None,
                        )
                        for item in specification.environment
                    ),
                ),
            ),
            repository_slug=repository.slug.value,
            default_branch=repository.default_branch,
            installation_id=connection.installation_id,
            source_commit_sha=onboarding.source_commit_sha,
            source_inspection=_inspection(preparation.result),
        )


@command_handler(GetHostingDeliveryConfigurationContextCommand)
class GetHostingDeliveryConfigurationContextHandler(_HostingContextReader):
    async def execute(
        self, command: GetHostingDeliveryConfigurationContextCommand
    ) -> HostingDeliveryConfigurationExecutionContext:
        request = command.request
        onboarding = await self._accepted(request)
        if (
            onboarding.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURING
            or onboarding.parameters is None
        ):
            raise _unavailable()
        project, _service, repository, connection = await self._repository_access(onboarding)
        environments = {item.id: item for item in project.environments}
        parameters = onboarding.parameters
        environment_contexts: list[HostingDeliveryEnvironmentContext] = []
        environment_names: tuple[Literal["development", "production"], ...] = (
            "development",
            "production",
        )
        for environment_id, environment_name in zip(
            (parameters.development_environment_id, parameters.production_environment_id),
            environment_names,
            strict=True,
        ):
            environment = environments.get(environment_id)
            if (
                environment is None
                or environment.lifetime is not EnvironmentLifetime.PERSISTENT
                or environment.customer_server_id is None
                or environment.domain is None
            ):
                raise _unavailable()
            environment_contexts.append(
                HostingDeliveryEnvironmentContext(
                    environment_id=environment.id,
                    server_id=environment.customer_server_id,
                    name=environment_name,
                    domain=environment.domain.value,
                    required_reviewer_ids=(
                        onboarding.production_reviewer_ids
                        if environment_name == "production"
                        else ()
                    ),
                    ssh_username=DEPLOYMENT_SSH_USERNAME,
                )
            )
        assert connection.installation_id is not None

        server_contexts: list[HostingDeliveryServerContext] = []
        for server_id in (parameters.development_server_id, parameters.production_server_id):
            server = await self.servers.get(
                organization_id=project.organization_id, server_id=server_id
            )
            if server is None:
                raise _unavailable()
            configuration = await self.server_configurations.get_latest(
                organization_id=project.organization_id, server_id=server_id
            )
            server_contexts.append(
                HostingDeliveryServerContext(
                    server_id=server_id,
                    server_version=server.version,
                    verified=server.status is CustomerServerStatus.VERIFIED,
                    configuration_succeeded=(
                        configuration is not None
                        and configuration.status is ServerConfigurationStatus.SUCCEEDED
                    ),
                )
            )
        return HostingDeliveryConfigurationExecutionContext(
            project_id=project.id,
            revision=onboarding.revision,
            repository_slug=repository.slug.value,
            installation_id=connection.installation_id,
            environments=(environment_contexts[0], environment_contexts[1]),
            servers=(server_contexts[0], server_contexts[1]),
        )


@command_handler(GetHostingDisconnectionContextCommand)
class GetHostingDisconnectionContextHandler(_HostingContextReader):
    async def execute(
        self, command: GetHostingDisconnectionContextCommand
    ) -> HostingDisconnectionExecutionContext:
        request = command.request
        onboarding = await self._accepted(request)
        if onboarding.stage is not ProjectOnboardingStage.DELIVERY_DISCONNECTING:
            raise _unavailable()
        project, _service, repository, connection = await self._repository_access(onboarding)
        assert connection.installation_id is not None
        return HostingDisconnectionExecutionContext(
            project_id=project.id,
            revision=onboarding.revision,
            repository_slug=repository.slug.value,
            installation_id=connection.installation_id,
        )


def _inspection(result: SourceInspection) -> SourcePreparationObservation:
    return SourcePreparationObservation(
        commit_sha=result.source_revision.commit_sha,
        archive_sha256=result.archive_sha256,
        expanded_size_bytes=result.expanded_size_bytes,
        application_type=result.application_type,  # type: ignore[arg-type]
        detected_frameworks=result.detected_frameworks,
        dockerfile_paths=result.dockerfile_paths,
        dependency_manifest_paths=result.dependency_manifest_paths,
        ci_workflow_paths=result.ci_workflow_paths,
        deployment_configuration_paths=result.deployment_configuration_paths,
        warnings=result.warnings,
        path_lists_truncated=result.path_lists_truncated,
        manifest_scan_limited=result.manifest_scan_limited,
        application_module=result.application_module,
        dependency_manifest_path=result.dependency_manifest_path,
    )


def _github_connection(connection: SourceControlConnection | None) -> bool:
    return bool(
        connection is not None
        and connection.connected
        and connection.provider is SourceControlProvider.GITHUB
        and connection.installation_id is not None
    )


def _unavailable() -> HubApplicationError:
    return HubApplicationError(
        "hosting_execution_unavailable",
        "Accepted hosting execution context is no longer available",
        kind="conflict",
    )
