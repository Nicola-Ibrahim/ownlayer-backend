"""Accept durable revocation of Hub-managed GitHub deployment secrets."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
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
from hub.domain.source_control.connection import SourceControlProvider
from ownlayer_contracts.hosting import (
    disconnect_hosting_delivery,
)


class DisconnectDeliveryResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    stage: ProjectOnboardingStage
    onboarding_revision: int


class DisconnectDeliveryCommand(BaseModel, Command[DisconnectDeliveryResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.delivery.disconnect", resource="project_onboarding"
    )

    project_id: UUID


@command_handler(DisconnectDeliveryCommand)
class DisconnectDeliveryHandler:
    def __init__(
        self,
        onboardings: ProjectOnboardingRepository,
        projects: ProjectRepository,
        services: ServiceRepository,
        repositories: ConnectedRepositoryStore,
        connections: SourceControlConnectionRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._onboardings = onboardings
        self._projects = projects
        self._services = services
        self._repositories = repositories
        self._connections = connections
        self._outbox = outbox

    async def execute(self, command: DisconnectDeliveryCommand) -> DisconnectDeliveryResult:
        onboarding = await self._onboardings.get_for_update(project_id=command.project_id)
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        if onboarding.stage is ProjectOnboardingStage.CONFIGURATION_ACCEPTED:
            return DisconnectDeliveryResult(
                project_id=onboarding.project_id,
                stage=onboarding.stage,
                onboarding_revision=onboarding.revision,
            )
        if onboarding.stage is ProjectOnboardingStage.DELIVERY_DISCONNECTING:
            await self._outbox.schedule(
                disconnect_hosting_delivery(command.project_id, onboarding.revision)
            )
            return DisconnectDeliveryResult(
                project_id=onboarding.project_id,
                stage=onboarding.stage,
                onboarding_revision=onboarding.revision,
            )
        if (
            onboarding.stage
            not in {
                ProjectOnboardingStage.DELIVERY_CONFIGURED,
                ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED,
            }
            or onboarding.parameters is None
        ):
            raise HubApplicationError(
                "delivery_not_configured",
                "Configured customer delivery is required before disconnection",
                kind="conflict",
            )
        project = await self._projects.get(command.project_id)
        if project is None:
            raise HubApplicationError(
                "project_not_found", "Project was not found", kind="not_found"
            )
        service = await self._services.get(
            project_id=project.id, service_id=onboarding.parameters.service_id
        )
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
        connection = await self._connections.get_source_control_connection(
            project_id=project.id, connector_id=repository.connection_id
        )
        if (
            repository.provider is not SourceControlProvider.GITHUB
            or connection is None
            or not connection.connected
            or connection.installation_id is None
        ):
            raise HubApplicationError(
                "github_repository_required",
                "Reconnect the configured GitHub repository to revoke deployment secrets",
                kind="unavailable",
            )
        disconnecting = onboarding.begin_delivery_disconnect()
        if not await self._onboardings.save(disconnecting, expected_revision=onboarding.revision):
            raise HubApplicationError(
                "delivery_disconnection_changed",
                "Project onboarding changed while delivery disconnection was accepted",
                kind="conflict",
            )
        await self._outbox.schedule(
            disconnect_hosting_delivery(command.project_id, disconnecting.revision)
        )
        return DisconnectDeliveryResult(
            project_id=disconnecting.project_id,
            stage=disconnecting.stage,
            onboarding_revision=disconnecting.revision,
        )
