"""Revise a service while preserving accepted configuration snapshots."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import ConnectedRepositoryRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.specification import DeploymentSpecification
from hub.domain.errors import DomainError
from shared.mediator import AuthorizationMetadata, Command, command_handler


class UpdateServiceReleaseResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    environment_id: UUID
    deployment_id: UUID
    activated_at: datetime


class UpdateServiceResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    service_id: UUID
    project_id: UUID
    source_repository_id: UUID
    configuration_revision: int
    specification: DeploymentSpecification
    active_releases: tuple[UpdateServiceReleaseResult, ...] = ()


class UpdateServiceCommand(BaseModel, Command[UpdateServiceResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="services.update", resource="service"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    project_id: UUID
    service_id: UUID
    source_repository_id: UUID
    specification: DeploymentSpecification


@command_handler(UpdateServiceCommand)
class UpdateServiceHandler:
    def __init__(
        self, services: ServiceRepository, integrations: ConnectedRepositoryRepository
    ) -> None:
        self._services = services
        self._integrations = integrations

    async def execute(self, command: UpdateServiceCommand) -> UpdateServiceResult:
        current = await self._services.get(
            project_id=command.project_id,
            service_id=command.service_id,
        )
        if current is None:
            raise HubApplicationError("service_not_found", "Service not found", kind="not_found")
        repository = await self._integrations.get_repository_state(
            project_id=command.project_id,
            repository_id=command.source_repository_id,
        )
        if repository is None or not repository.connected:
            raise HubApplicationError(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        try:
            updated = current.revise(
                source_repository_id=command.source_repository_id,
                specification=command.specification,
            )
        except DomainError as error:
            raise HubApplicationError(
                "invalid_service", "Service configuration is invalid", kind="invalid"
            ) from error
        if updated is current:
            return UpdateServiceResult(
                service_id=current.id,
                project_id=current.project_id,
                source_repository_id=current.source_repository_id,
                configuration_revision=current.configuration_revision,
                specification=current.specification,
            )
        if not await self._services.save(updated, expected_revision=current.configuration_revision):
            raise HubApplicationError(
                "service_conflict",
                "Service changed concurrently or its name is already in use",
                kind="conflict",
            )
        return UpdateServiceResult(
            service_id=updated.id,
            project_id=updated.project_id,
            source_repository_id=updated.source_repository_id,
            configuration_revision=updated.configuration_revision,
            specification=updated.specification,
        )
