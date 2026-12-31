"""Accept durable configuration of customer-owned GitHub environments."""

from typing import Annotated, ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
)
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.infrastructure.server import CustomerServerStatus
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.source_control.connection import SourceControlProvider
from ownlayer_contracts.hosting import (
    configure_hosting_delivery,
)


class ConfigureDeploymentEnvironmentsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    stage: ProjectOnboardingStage
    onboarding_revision: int = Field(ge=4)


class ConfigureDeploymentEnvironmentsCommand(
    BaseModel, Command[ConfigureDeploymentEnvironmentsResult]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.delivery.configure", resource="project_onboarding"
    )

    project_id: UUID
    production_reviewer_ids: tuple[Annotated[int, Field(gt=0)], ...] = Field(
        min_length=1, max_length=6
    )

    @model_validator(mode="after")
    def require_unique_reviewers(self) -> ConfigureDeploymentEnvironmentsCommand:
        if len(set(self.production_reviewer_ids)) != len(self.production_reviewer_ids):
            raise ValueError("Production reviewer identities must be unique")
        return self


@command_handler(ConfigureDeploymentEnvironmentsCommand)
class ConfigureDeploymentEnvironmentsHandler:
    def __init__(
        self,
        onboardings: ProjectOnboardingRepository,
        projects: ProjectRepository,
        services: ServiceRepository,
        repositories: ConnectedRepositoryStore,
        connections: SourceControlConnectionRepository,
        servers: CustomerVpsRepository,
        configurations: ServerConfigurationRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._onboardings = onboardings
        self._projects = projects
        self._services = services
        self._repositories = repositories
        self._connections = connections
        self._servers = servers
        self._configurations = configurations
        self._outbox = outbox

    async def execute(
        self, command: ConfigureDeploymentEnvironmentsCommand
    ) -> ConfigureDeploymentEnvironmentsResult:
        onboarding = await self._onboardings.get_for_update(project_id=command.project_id)
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        if onboarding.stage is ProjectOnboardingStage.DELIVERY_CONFIGURING:
            if onboarding.production_reviewer_ids != command.production_reviewer_ids:
                raise _conflict("A different delivery configuration is already pending")
            await self._outbox.schedule(
                configure_hosting_delivery(command.project_id, onboarding.revision)
            )
            return ConfigureDeploymentEnvironmentsResult(
                project_id=onboarding.project_id,
                stage=onboarding.stage,
                onboarding_revision=onboarding.revision,
            )
        if onboarding.stage is ProjectOnboardingStage.DELIVERY_CONFIGURED:
            return ConfigureDeploymentEnvironmentsResult(
                project_id=onboarding.project_id,
                stage=onboarding.stage,
                onboarding_revision=onboarding.revision,
            )
        if (
            onboarding.stage
            not in {
                ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
                ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
            }
            or onboarding.parameters is None
        ):
            raise _conflict(
                "Merge and approve the generated configuration before configuring delivery"
            )
        parameters = onboarding.parameters
        project = await self._projects.get(command.project_id)
        if project is None:
            raise HubApplicationError(
                "project_not_found", "Project was not found", kind="not_found"
            )
        service = await self._services.get(project_id=project.id, service_id=parameters.service_id)
        if service is None:
            raise HubApplicationError(
                "service_not_found", "Service was not found", kind="not_found"
            )
        repository = await self._repositories.get_repository_state(
            project_id=project.id, repository_id=service.source_repository_id
        )
        if repository is None or not repository.connected:
            raise HubApplicationError(
                "repository_not_found",
                "Connected service repository was not found",
                kind="not_found",
            )
        if repository.provider is not SourceControlProvider.GITHUB:
            raise HubApplicationError(
                "github_repository_required",
                "Deployment environment configuration currently requires GitHub",
                kind="invalid",
            )
        connection = await self._connections.get_source_control_connection(
            project_id=project.id, connector_id=repository.connection_id
        )
        if (
            connection is None
            or not connection.connected
            or connection.installation_id is None
            or connection.provider is not SourceControlProvider.GITHUB
        ):
            raise HubApplicationError(
                "connector_disconnected",
                "Reconnect GitHub before configuring delivery",
                kind="conflict",
            )
        environments = {item.id: item for item in project.environments}
        development_environment = environments.get(parameters.development_environment_id)
        production_environment = environments.get(parameters.production_environment_id)
        if (
            development_environment is None
            or development_environment.customer_server_id != parameters.development_server_id
            or development_environment.domain is None
            or production_environment is None
            or production_environment.customer_server_id != parameters.production_server_id
            or production_environment.domain is None
        ):
            raise _conflict(
                "Project environment hosting no longer matches the approved configuration"
            )
        if parameters.development_server_id == parameters.production_server_id:
            raise HubApplicationError(
                "distinct_customer_servers_required",
                "Development and production require distinct customer servers",
                kind="invalid",
            )
        for server_id in (parameters.development_server_id, parameters.production_server_id):
            server_record = await self._servers.get_for_update(
                organization_id=project.organization_id, server_id=server_id
            )
            if server_record is None:
                raise HubApplicationError("server_not_found", "Server not found", kind="not_found")
            server, ciphertext, key_id = server_record
            operation = await self._configurations.get_latest(
                organization_id=project.organization_id, server_id=server_id
            )
            if (
                server.status is not CustomerServerStatus.VERIFIED
                or ciphertext is None
                or key_id is None
            ):
                raise _conflict("Verified customer server deployment credentials are required")
            if (
                operation is None
                or operation.status is not ServerConfigurationStatus.SUCCEEDED
                or operation.deployment_public_key is None
            ):
                raise _conflict("Configure the approved runtime on both servers first")
        configuring = onboarding.begin_delivery_configuration(
            production_reviewer_ids=command.production_reviewer_ids
        )
        if configuring is not onboarding and not await self._onboardings.save(
            configuring, expected_revision=onboarding.revision
        ):
            raise _conflict("Project onboarding changed while delivery configuration was accepted")
        await self._outbox.schedule(
            configure_hosting_delivery(command.project_id, configuring.revision)
        )
        return ConfigureDeploymentEnvironmentsResult(
            project_id=configuring.project_id,
            stage=configuring.stage,
            onboarding_revision=configuring.revision,
        )


def _conflict(message: str) -> HubApplicationError:
    return HubApplicationError("delivery_configuration_changed", message, kind="conflict")
