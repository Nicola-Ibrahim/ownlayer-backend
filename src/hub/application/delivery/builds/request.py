"""Accept a build only for an immutable commit and a configured image-build target."""

from typing import ClassVar, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.delivery import BuildRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import SourceControlQueries
from hub.application.messages.delivery import BuildExecutionRequested
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.queries import (
    get_repository_provider_access,
)
from hub.domain.delivery.build import Build, BuildExecutionStrategy, BuildStatus
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.resources.target import TargetCapability
from shared.mediator import AuthorizationMetadata, Command, command_handler


class AcceptedBuild(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    build_id: UUID
    project_id: UUID
    repository_id: UUID
    source_commit_sha: str
    status: BuildStatus
    execution_strategy: BuildExecutionStrategy
    generation: int
    service_id: UUID | None = None
    service_configuration_revision: int | None = None


class RequestBuildCommand(BaseModel, Command[AcceptedBuild]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.builds.request", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    service_id: UUID | None = None
    source_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    dockerfile_path: str = Field(default="Dockerfile", min_length=1, max_length=255)
    build_context: str = Field(default=".", min_length=1, max_length=255)
    architecture: Literal["linux_amd64", "linux_arm64"] = "linux_amd64"


@command_handler(RequestBuildCommand)
class RequestBuildHandler:
    def __init__(
        self,
        repository: BuildRepository,
        integrations: SourceControlQueries,
        services: ServiceRepository,
        outbox: TransactionalOutbox,
        catalog: ApprovedResourceCatalog,
        build_target_id: str,
    ) -> None:
        self.repository = repository
        self.integrations = integrations
        self.services = services
        self.outbox = outbox
        self.catalog = catalog
        self.build_target_id = build_target_id

    async def execute(self, command: RequestBuildCommand) -> AcceptedBuild:
        target = None
        if command.service_id is None:
            target = self.catalog.require_target(self.build_target_id)
            target.require(TargetCapability.IMAGE_BUILD)
        await get_repository_provider_access(
            self.integrations,
            project_id=command.project_id,
            repository_id=command.repository_id,
        )
        service_id = None
        service_revision = None
        service_configuration = None
        dockerfile_path = command.dockerfile_path
        build_context = command.build_context
        if command.service_id is not None:
            service = await self.services.get_for_update(
                project_id=command.project_id,
                service_id=command.service_id,
            )
            if service is None:
                raise HubApplicationError(
                    "service_not_found", "Service not found", kind="not_found"
                )
            if service.source_repository_id != command.repository_id:
                raise HubApplicationError(
                    "service_repository_mismatch",
                    "Service is not associated with the requested repository",
                    kind="conflict",
                )
            service_id = service.id
            service_revision = service.configuration_revision
            service_configuration = service.specification
            dockerfile_path = service.specification.dockerfile
            build_context = service.specification.build_context
        if target is not None:
            capacity = await self.repository.lock_build_capacity(
                target_id=target.id,
                capacity=target.capacity,
            )
            capacity.require_available()
        now = await self.repository.current_time()
        if target is None:
            assert (
                service_id is not None
                and service_revision is not None
                and service_configuration is not None
            )
            build = Build.accept_customer_workflow(
                build_id=uuid4(),
                project_id=command.project_id,
                repository_id=command.repository_id,
                source_revision=SourceRevision(command.source_commit_sha),
                architecture=command.architecture,
                dockerfile_path=dockerfile_path,
                build_context=build_context,
                service_id=service_id,
                service_configuration_revision=service_revision,
                service_configuration=service_configuration,
                now=now,
            )
        else:
            build = Build.accept(
                build_id=uuid4(),
                project_id=command.project_id,
                repository_id=command.repository_id,
                target=target,
                source_revision=SourceRevision(command.source_commit_sha),
                architecture=command.architecture,
                dockerfile_path=dockerfile_path,
                build_context=build_context,
                service_id=service_id,
                service_configuration_revision=service_revision,
                service_configuration=service_configuration,
                now=now,
            )
        await self.repository.add(build)
        await self.outbox.schedule(
            BuildExecutionRequested(build.id, build.generation, build.execution_strategy),
            available_at=now,
        )
        return AcceptedBuild(
            build_id=build.id,
            project_id=build.project_id,
            repository_id=build.repository_id,
            source_commit_sha=build.source_revision.commit_sha,
            status=build.status,
            execution_strategy=build.execution_strategy,
            generation=build.generation,
            service_id=build.service_id,
            service_configuration_revision=build.service_configuration_revision,
        )
