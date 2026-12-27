"""Create a project service from a repository owned by that project."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import ConnectedRepositoryRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.specification import DeploymentSpecification
from hub.domain.services.service import Service
from shared.mediator import AuthorizationMetadata, Command, command_handler


class ActiveServiceReleaseResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    environment_id: UUID
    deployment_id: UUID
    activated_at: datetime


class ServiceResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    service_id: UUID
    project_id: UUID
    source_repository_id: UUID
    configuration_revision: int
    specification: DeploymentSpecification
    active_releases: tuple[ActiveServiceReleaseResult, ...] = ()


class CreateServiceCommand(BaseModel, Command[ServiceResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="services.create", resource="service"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    project_id: UUID
    source_repository_id: UUID
    specification: DeploymentSpecification


@command_handler(CreateServiceCommand)
class CreateServiceHandler:
    def __init__(
        self, services: ServiceRepository, integrations: ConnectedRepositoryRepository
    ) -> None:
        self._services = services
        self._integrations = integrations

    async def execute(self, command: CreateServiceCommand) -> ServiceResult:
        repository = await self._integrations.get_repository_state(
            project_id=command.project_id,
            repository_id=command.source_repository_id,
        )
        if repository is None or not repository.connected:
            raise HubApplicationError(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        service = Service(
            id=uuid4(),
            project_id=command.project_id,
            source_repository_id=command.source_repository_id,
            configuration_revision=1,
            specification=command.specification,
        )
        if not await self._services.add(service):
            raise HubApplicationError(
                "service_name_conflict",
                "A service with this name already exists in the project",
                kind="conflict",
            )
        return ServiceResult(
            service_id=service.id,
            project_id=service.project_id,
            source_repository_id=service.source_repository_id,
            configuration_revision=service.configuration_revision,
            specification=service.specification,
        )
