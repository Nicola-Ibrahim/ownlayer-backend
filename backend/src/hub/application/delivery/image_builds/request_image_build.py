"""Accept a build only for an immutable commit and a configured image-build target."""

from typing import ClassVar, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import ImageBuildRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import SourceControlQueries
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)
from hub.domain.delivery.image_build import (
    ImageBuild,
    ImageBuildExecutionStrategy,
    ImageBuildStatus,
)
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.resources.target import TargetCapability
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.delivery import (
    image_build,
    workflow_image_build,
)


class AcceptedImageBuild(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    build_id: UUID
    project_id: UUID
    repository_id: UUID
    source_commit_sha: str
    status: ImageBuildStatus
    execution_strategy: ImageBuildExecutionStrategy
    generation: int
    service_id: UUID | None = None
    service_configuration_revision: int | None = None
    replayed: bool = False


class RequestImageBuildCommand(BaseModel, Command[AcceptedImageBuild]):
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
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


@command_handler(RequestImageBuildCommand)
class RequestImageBuildHandler:
    def __init__(
        self,
        repository: ImageBuildRepository,
        integrations: SourceControlQueries,
        services: ServiceRepository,
        outbox: TransactionalOutbox,
        catalog: ApprovedResourceCatalog,
        build_target_id: str,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self.repository = repository
        self.integrations = integrations
        self.services = services
        self.outbox = outbox
        self.catalog = catalog
        self.build_target_id = build_target_id
        self.principal = principal

    async def execute(self, command: RequestImageBuildCommand) -> AcceptedImageBuild:
        existing = await self.repository.find_idempotent_request(
            project_id=command.project_id,
            requester_id=self.principal.user_id,
            key=command.idempotency_key,
        )
        if existing is not None:
            self._require_matching_request(existing.build, command)
            return AcceptedImageBuild(
                build_id=existing.build.id,
                project_id=existing.build.project_id,
                repository_id=existing.build.repository_id,
                source_commit_sha=existing.build.source_revision.commit_sha,
                status=existing.build.status,
                execution_strategy=existing.build.execution_strategy,
                generation=existing.build.generation,
                service_id=existing.build.service_id,
                service_configuration_revision=existing.build.service_configuration_revision,
                replayed=True,
            )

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
            existing = await self.repository.find_idempotent_request(
                project_id=command.project_id,
                requester_id=self.principal.user_id,
                key=command.idempotency_key,
            )
            if existing is not None:
                self._require_matching_request(existing.build, command)
                return AcceptedImageBuild(
                    build_id=existing.build.id,
                    project_id=existing.build.project_id,
                    repository_id=existing.build.repository_id,
                    source_commit_sha=existing.build.source_revision.commit_sha,
                    status=existing.build.status,
                    execution_strategy=existing.build.execution_strategy,
                    generation=existing.build.generation,
                    service_id=existing.build.service_id,
                    service_configuration_revision=existing.build.service_configuration_revision,
                    replayed=True,
                )
            capacity.require_available()
        now = await self.repository.current_time()
        if target is None:
            assert (
                service_id is not None
                and service_revision is not None
                and service_configuration is not None
            )
            build = ImageBuild.accept_customer_workflow(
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
            build = ImageBuild.accept(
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
        persisted = await self.repository.add_idempotent_request(
            build=build,
            requester_id=self.principal.user_id,
            key=command.idempotency_key,
        )
        if persisted.replayed:
            self._require_matching_request(persisted.build, command)
            return AcceptedImageBuild(
                build_id=persisted.build.id,
                project_id=persisted.build.project_id,
                repository_id=persisted.build.repository_id,
                source_commit_sha=persisted.build.source_revision.commit_sha,
                status=persisted.build.status,
                execution_strategy=persisted.build.execution_strategy,
                generation=persisted.build.generation,
                service_id=persisted.build.service_id,
                service_configuration_revision=persisted.build.service_configuration_revision,
                replayed=True,
            )
        await self.outbox.schedule(
            (
                workflow_image_build(persisted.build.id, persisted.build.generation, version=None)
                if persisted.build.execution_strategy
                is ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                else image_build(persisted.build.id, persisted.build.generation)
            ),
            available_at=now,
        )
        return AcceptedImageBuild(
            build_id=persisted.build.id,
            project_id=persisted.build.project_id,
            repository_id=persisted.build.repository_id,
            source_commit_sha=persisted.build.source_revision.commit_sha,
            status=persisted.build.status,
            execution_strategy=persisted.build.execution_strategy,
            generation=persisted.build.generation,
            service_id=persisted.build.service_id,
            service_configuration_revision=persisted.build.service_configuration_revision,
            replayed=False,
        )

    @staticmethod
    def _require_matching_request(build: ImageBuild, command: RequestImageBuildCommand) -> None:
        matches = (
            build.project_id == command.project_id
            and build.repository_id == command.repository_id
            and build.service_id == command.service_id
            and build.source_revision.commit_sha == command.source_commit_sha
            and build.architecture == command.architecture
        )
        if command.service_id is None:
            matches = (
                matches
                and build.dockerfile_path == command.dockerfile_path
                and build.build_context == command.build_context
            )
        if not matches:
            raise HubApplicationError(
                "idempotency_conflict",
                "Idempotency key was already used for a different build request",
                kind="conflict",
            )
