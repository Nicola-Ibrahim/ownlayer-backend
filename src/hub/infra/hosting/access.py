"""Read and persist hosting state through short ACTION transactions."""

from typing import cast
from uuid import UUID

from dishka import AsyncContainer

from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
)
from hub.application.interfaces.onboarding import HostingAccess, ProjectOnboardingRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import ConnectedRepositoryRepository
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.infrastructure.server import CustomerVps
from hub.domain.infrastructure.server_configuration import ServerConfigurationOperation
from hub.domain.projects.project import Project
from hub.domain.services.service import Service
from hub.domain.source_control.repository import ConnectedRepository
from hub.domain.source_control.source_preparation import SourcePreparation
from shared.infra.action import execute_in_action


class ActionHostingAccess(HostingAccess):
    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    async def get_project(self, project_id: UUID) -> Project | None:
        async def read(action: AsyncContainer) -> Project | None:
            repository = cast(ProjectRepository, await action.get(ProjectRepository))
            return await repository.get(project_id)

        return await execute_in_action(self._container, read)

    async def get_onboarding(self, project_id: UUID) -> ProjectOnboarding | None:
        async def read(action: AsyncContainer) -> ProjectOnboarding | None:
            repository = cast(
                ProjectOnboardingRepository, await action.get(ProjectOnboardingRepository)
            )
            return await repository.get(project_id=project_id)

        return await execute_in_action(self._container, read)

    async def get_service(self, *, project_id: UUID, service_id: UUID) -> Service | None:
        async def read(action: AsyncContainer) -> Service | None:
            repository = cast(ServiceRepository, await action.get(ServiceRepository))
            return await repository.get(project_id=project_id, service_id=service_id)

        return await execute_in_action(self._container, read)

    async def get_repository(
        self, *, project_id: UUID, repository_id: UUID
    ) -> ConnectedRepository | None:
        async def read(action: AsyncContainer) -> ConnectedRepository | None:
            repository = cast(
                ConnectedRepositoryRepository, await action.get(ConnectedRepositoryRepository)
            )
            return await repository.get_repository_state(
                project_id=project_id, repository_id=repository_id
            )

        return await execute_in_action(self._container, read)

    async def get_source_preparation(
        self, *, project_id: UUID, preparation_id: UUID
    ) -> SourcePreparation | None:
        async def read(action: AsyncContainer) -> SourcePreparation | None:
            repository = cast(
                SourcePreparationRepository, await action.get(SourcePreparationRepository)
            )
            return await repository.get(project_id=project_id, preparation_id=preparation_id)

        return await execute_in_action(self._container, read)

    async def save_onboarding(
        self, onboarding: ProjectOnboarding, *, expected_revision: int
    ) -> bool:
        async def persist(action: AsyncContainer) -> bool:
            repository = cast(
                ProjectOnboardingRepository, await action.get(ProjectOnboardingRepository)
            )
            current = await repository.get_for_update(project_id=onboarding.project_id)
            if current is None or current.revision != expected_revision:
                return False
            return await repository.save(onboarding, expected_revision=expected_revision)

        return await execute_in_action(self._container, persist)

    async def get_server_deployment_context(
        self, *, organization_id: UUID, server_id: UUID
    ) -> tuple[CustomerVps, bytes | None, str | None] | None:
        async def read(
            action: AsyncContainer,
        ) -> tuple[CustomerVps, bytes | None, str | None] | None:
            servers = cast(CustomerVpsRepository, await action.get(CustomerVpsRepository))
            record = await servers.get_for_update(
                organization_id=organization_id, server_id=server_id
            )
            if record is None:
                return None
            server, _management_ciphertext, _management_key_id = record
            ciphertext, key_id = await servers.get_deployment_credential(
                organization_id=organization_id, server_id=server_id
            )
            return server, ciphertext, key_id

        return await execute_in_action(self._container, read)

    async def get_server_configuration(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerConfigurationOperation | None:
        async def read(action: AsyncContainer) -> ServerConfigurationOperation | None:
            repository = cast(
                ServerConfigurationRepository, await action.get(ServerConfigurationRepository)
            )
            return await repository.get_latest(organization_id=organization_id, server_id=server_id)

        return await execute_in_action(self._container, read)
