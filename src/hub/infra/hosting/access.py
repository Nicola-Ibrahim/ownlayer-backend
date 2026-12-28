"""Read and persist hosting state through short ACTION transactions."""

from typing import Any, cast
from uuid import UUID

from dishka import AsyncContainer

from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
)
from hub.application.interfaces.onboarding import (
    DeliveryServerContext,
    HostingAccess,
    HostingConfigurationContext,
    ProjectOnboardingRepository,
)
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import ConnectedRepositoryRepository
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.projects.project import Project
from hub.infra.authorization import authorize_protected_operation
from identity.contracts import AuthenticatedPrincipal
from shared.authorization.credentials import RequestCredentials
from shared.infra.action import execute_in_action
from shared.mediator import Command, Query


class ActionHostingAccess(HostingAccess):
    def __init__(self, container: AsyncContainer, credentials: RequestCredentials) -> None:
        self._container = container
        self._credentials = credentials

    async def get_configuration_context(self, project_id: UUID) -> HostingConfigurationContext:
        async def read(action: AsyncContainer) -> HostingConfigurationContext:
            return await self._configuration_context(action, project_id)

        return await execute_in_action(self._container, read)

    async def get_delivery_configuration_context(
        self, project_id: UUID
    ) -> tuple[HostingConfigurationContext, tuple[DeliveryServerContext | None, ...]]:
        async def read(
            action: AsyncContainer,
        ) -> tuple[HostingConfigurationContext, tuple[DeliveryServerContext | None, ...]]:
            context = await self._configuration_context(action, project_id)
            project = context.project
            onboarding = context.onboarding
            if project is None or onboarding is None or onboarding.parameters is None:
                return context, ()
            parameters = onboarding.parameters
            server_ids = (parameters.development_server_id, parameters.production_server_id)
            servers = cast(CustomerVpsRepository, await action.get(CustomerVpsRepository))
            configurations = cast(
                ServerConfigurationRepository, await action.get(ServerConfigurationRepository)
            )
            contexts: dict[UUID, DeliveryServerContext | None] = {}
            for server_id in sorted(set(server_ids)):
                record = await servers.get_for_update(
                    organization_id=project.organization_id, server_id=server_id
                )
                if record is None:
                    contexts[server_id] = None
                    continue
                server, _management_ciphertext, _management_key_id = record
                ciphertext, key_id = await servers.get_deployment_credential(
                    organization_id=project.organization_id, server_id=server_id
                )
                configuration = await configurations.get_latest(
                    organization_id=project.organization_id, server_id=server_id
                )
                contexts[server_id] = DeliveryServerContext(
                    server=server,
                    deployment_credential=ciphertext,
                    deployment_key_id=key_id,
                    configuration=configuration,
                )
            return context, tuple(contexts[server_id] for server_id in server_ids)

        return await execute_in_action(self._container, read)

    async def _configuration_context(
        self, action: AsyncContainer, project_id: UUID
    ) -> HostingConfigurationContext:
        projects = cast(ProjectRepository, await action.get(ProjectRepository))
        onboarding_repository = cast(
            ProjectOnboardingRepository, await action.get(ProjectOnboardingRepository)
        )
        project = await projects.get(project_id)
        onboarding = await onboarding_repository.get(project_id=project_id)
        service = None
        repository_state = None
        source_preparation = None
        if onboarding is not None and onboarding.parameters is not None:
            services = cast(ServiceRepository, await action.get(ServiceRepository))
            service = await services.get(
                project_id=project_id, service_id=onboarding.parameters.service_id
            )
            if service is not None:
                repositories = cast(
                    ConnectedRepositoryRepository,
                    await action.get(ConnectedRepositoryRepository),
                )
                repository_state = await repositories.get_repository_state(
                    project_id=project_id, repository_id=service.source_repository_id
                )
        if onboarding is not None and onboarding.source_preparation_id is not None:
            preparations = cast(
                SourcePreparationRepository, await action.get(SourcePreparationRepository)
            )
            source_preparation = await preparations.get(
                project_id=project_id,
                preparation_id=onboarding.source_preparation_id,
            )
        return HostingConfigurationContext(
            project=project,
            onboarding=onboarding,
            service=service,
            repository=repository_state,
            source_preparation=source_preparation,
        )

    async def save_onboarding(
        self,
        onboarding: ProjectOnboarding,
        *,
        expected_revision: int,
        principal: AuthenticatedPrincipal,
        operation: Command[Any] | Query[Any],
        expected_project: Project | None = None,
        expected_service_configuration_revision: tuple[UUID, int] | None = None,
    ) -> bool:
        async def persist(action: AsyncContainer) -> bool:
            await authorize_protected_operation(
                action, operation, principal=principal, credentials=self._credentials
            )
            repository = cast(
                ProjectOnboardingRepository, await action.get(ProjectOnboardingRepository)
            )
            current = await repository.get_for_update(project_id=onboarding.project_id)
            if current is None or current.revision != expected_revision:
                return False
            if expected_project is not None:
                projects = cast(ProjectRepository, await action.get(ProjectRepository))
                project = await projects.get_for_update(onboarding.project_id)
                if project != expected_project:
                    return False
            if expected_service_configuration_revision is not None:
                service_id, expected_configuration_revision = (
                    expected_service_configuration_revision
                )
                services = cast(ServiceRepository, await action.get(ServiceRepository))
                service = await services.get_for_update(
                    project_id=onboarding.project_id,
                    service_id=service_id,
                )
                if (
                    service is None
                    or service.configuration_revision != expected_configuration_revision
                ):
                    return False
            return await repository.save(onboarding, expected_revision=expected_revision)

        return await execute_in_action(self._container, persist)
