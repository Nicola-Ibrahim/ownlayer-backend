"""Accept an idempotent request for an approved infrastructure resource."""

from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.provisioning import (
    DatabaseCredentialGenerator,
    ResourceCredentialCipher,
)
from hub.application.interfaces.resources import (
    ResourceConnectionSecret,
    ResourceRepository,
    ResourceRequestReplay,
)
from hub.application.resources.catalog import ApprovedResourceCatalog, VirtualMachineOption
from hub.application.shared.errors import HubApplicationError, resource_not_found
from hub.domain.errors import (
    LeaseViolation,
    ResourceQuotaExceeded,
    ResourceQuotaUnconfigured,
    ResourceScopeMismatch,
)
from hub.domain.projects.environment import EnvironmentLifetime
from hub.domain.resources.idempotency import IdempotencyKey
from hub.domain.resources.operation import OperationStatus, ResourceOperation
from hub.domain.resources.resource import Resource, ResourceName
from hub.domain.resources.specification import (
    DatabaseSpecification,
    ResourceSpecification,
    VirtualMachineSpecification,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.resources import (
    resource_operation,
)

RESOURCE_REQUEST_ROUTE = "/api/v1/resources"


class AcceptedResourceRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    resource_id: UUID
    operation_id: UUID
    status: OperationStatus
    replayed: bool = False


@dataclass(frozen=True)
class ResourceRequestInput:
    environment_id: UUID
    display_name: str
    template_id: str
    version: str
    target_id: str
    size_id: str
    ttl_seconds: int


class RequestResourceProvisioningCommand(BaseModel, Command[AcceptedResourceRequest]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.request", resource="resource"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    request: ResourceRequestInput
    idempotency_key: str


class ResourceRequestOperation:
    """Apply the resource request rules inside the caller's ACTION transaction."""

    def __init__(
        self,
        repository: ResourceRepository,
        projects: ProjectRepository,
        outbox: TransactionalOutbox,
        catalog: ApprovedResourceCatalog,
        installation_id: UUID | None,
        credential_generator: DatabaseCredentialGenerator,
        credential_cipher: ResourceCredentialCipher | None,
    ) -> None:
        self.repository = repository
        self.projects = projects
        self.outbox = outbox
        self.catalog = catalog
        self.installation_id = installation_id
        self.credential_generator = credential_generator
        self.credential_cipher = credential_cipher

    async def execute(
        self, command: RequestResourceProvisioningCommand, *, actor_id: UUID
    ) -> AcceptedResourceRequest:
        idempotency_key = IdempotencyKey(command.idempotency_key)
        request = command.request
        replay = await self.repository.replay_request(
            project_id=command.project_id,
            actor_id=actor_id,
            route=RESOURCE_REQUEST_ROUTE,
            key=idempotency_key,
        )
        if replay is not None:
            resource, operation = self._validated_replay(replay, request)
            return AcceptedResourceRequest(
                resource_id=resource.id,
                operation_id=operation.id,
                status=operation.status,
                replayed=True,
            )
        option = self.catalog.require_option(
            template_id=request.template_id,
            version=request.version,
            target_id=request.target_id,
            size_id=request.size_id,
        )
        if self.installation_id is None:
            raise HubApplicationError(
                "installation_not_configured",
                "Platform installation is not configured",
                kind="unavailable",
            )
        target = self.catalog.require_target(request.target_id)
        project = await self.projects.get(command.project_id)
        environment = (
            None
            if project is None
            else next(
                (item for item in project.environments if item.id == request.environment_id), None
            )
        )
        if environment is None:
            raise HubApplicationError(
                "environment_not_found", "Environment was not found", kind="not_found"
            )
        if environment.lifetime is not EnvironmentLifetime.EPHEMERAL:
            raise HubApplicationError(
                "persistent_resource_lease_unsupported",
                "Leased resources cannot be attached to a persistent environment",
                kind="conflict",
            )
        await self.repository.initialize_target_quota(target.id, target.capacity)
        now = await self.repository.current_time()
        if isinstance(option, VirtualMachineOption):
            assert option.image_id is not None
            assert option.image_owner_id is not None
            assert option.network_profile_id is not None
            specification: ResourceSpecification | VirtualMachineSpecification = (
                VirtualMachineSpecification(
                    request.template_id,
                    request.version,
                    request.target_id,
                    request.size_id,
                    option.size.cpu_millis,
                    option.size.memory_bytes,
                    option.size.storage_bytes,
                    option.size.storage_enforcement,
                    image_id=option.image_id,
                    image_owner_id=option.image_owner_id,
                    network_profile_id=option.network_profile_id,
                )
            )
        else:
            specification = DatabaseSpecification(
                request.template_id,
                request.version,
                request.target_id,
                request.size_id,
                option.size.cpu_millis,
                option.size.memory_bytes,
                option.size.storage_bytes,
                option.size.storage_enforcement,
            )
        try:
            resource = Resource.request(
                resource_id=uuid4(),
                project_id=command.project_id,
                environment_id=request.environment_id,
                owner_id=actor_id,
                installation_id=self.installation_id,
                name=ResourceName(request.display_name),
                specification=specification,
                now=now,
                ttl_seconds=request.ttl_seconds,
                max_lifetime_seconds=option.max_lifetime_seconds,
            )
        except LeaseViolation as error:
            raise HubApplicationError(
                "resource_lifetime_exceeded",
                "Resource lifetime exceeds the approved resource policy",
                kind="invalid",
            ) from error
        admission = await self.repository.lock_admission(
            project_id=command.project_id,
            resource=resource,
        )
        replay = await self.repository.replay_request(
            project_id=command.project_id,
            actor_id=actor_id,
            route=RESOURCE_REQUEST_ROUTE,
            key=idempotency_key,
        )
        if replay is not None:
            resource, operation = self._validated_replay(replay, request)
            return AcceptedResourceRequest(
                resource_id=resource.id,
                operation_id=operation.id,
                status=operation.status,
                replayed=True,
            )
        try:
            resource = admission.require_admissible(resource)
        except ResourceScopeMismatch as error:
            raise HubApplicationError(
                "resource_scope_invalid",
                "Resource request is outside the project scope",
                kind="not_found",
            ) from error
        except ResourceQuotaExceeded as error:
            raise HubApplicationError(
                "quota_exceeded", "Resource request exceeds configured capacity", kind="conflict"
            ) from error
        except ResourceQuotaUnconfigured as error:
            raise HubApplicationError(
                "quota_unconfigured",
                "Required resource quota is not configured",
                kind="unavailable",
            ) from error
        except LeaseViolation as error:
            raise HubApplicationError(
                "resource_lifetime_exceeded",
                "Resource lifetime exceeds the project environment policy",
                kind="invalid",
            ) from error
        resource = resource.accepted_at(admission.accepted_at)
        credentials = None
        credential_cipher = self.credential_cipher
        if isinstance(specification, DatabaseSpecification):
            if credential_cipher is None:
                raise HubApplicationError(
                    "credentials_unavailable",
                    "Resource access is unavailable",
                    kind="unavailable",
                )
            credentials = self.credential_generator.generate()
        operation = ResourceOperation.provisioning_requested(
            operation_id=uuid4(),
            resource_id=resource.id,
            generation=resource.generation,
            now=admission.accepted_at,
            timeout=target.provisioning_timeout,
        )
        await self.repository.add_resource(resource)
        if credentials is not None:
            assert credential_cipher is not None
            await self.repository.store_connection(
                ResourceConnectionSecret(
                    resource_id=resource.id,
                    ciphertext=credential_cipher.encrypt(resource.id, credentials),
                    key_id=credential_cipher.key_id,
                )
            )
        await self.repository.add_operation(operation, created_at=admission.accepted_at)
        await self.repository.reserve_capacity(resource)
        await self.repository.record_idempotent_request(
            actor_id=actor_id,
            resource=resource,
            operation_id=operation.id,
            route=RESOURCE_REQUEST_ROUTE,
            key=idempotency_key,
            requested_ttl_seconds=request.ttl_seconds,
        )
        await self.outbox.schedule(
            resource_operation(operation.id), available_at=admission.accepted_at
        )
        return AcceptedResourceRequest(
            resource_id=resource.id,
            operation_id=operation.id,
            status=operation.status,
        )

    @staticmethod
    def _validated_replay(
        replay: ResourceRequestReplay, request: ResourceRequestInput
    ) -> tuple[Resource, ResourceOperation]:
        resource = replay.resource
        if resource is None:
            raise resource_not_found()
        matches = (
            resource.environment_id == request.environment_id
            and resource.name == ResourceName(request.display_name)
            and resource.specification.template_id == request.template_id
            and resource.specification.version == request.version
            and resource.specification.target_id == request.target_id
            and resource.specification.size_id == request.size_id
            and replay.requested_ttl_seconds is not None
            and replay.requested_ttl_seconds == request.ttl_seconds
        )
        if not matches:
            if replay.requested_ttl_seconds is None:
                raise HubApplicationError(
                    "idempotency_replay_unverifiable",
                    "This request predates stored immutable request details; use a new key",
                    kind="conflict",
                )
            raise HubApplicationError(
                "idempotency_conflict",
                "Idempotency key was already used for a different request",
                kind="conflict",
            )
        operation = replay.operation
        if operation is None or operation.resource_id != resource.id:
            raise resource_not_found()
        return resource, operation


@command_handler(RequestResourceProvisioningCommand)
class RequestResourceProvisioningHandler:
    def __init__(
        self,
        operation: ResourceRequestOperation,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._principal = principal
        self._operation = operation

    async def execute(self, command: RequestResourceProvisioningCommand) -> AcceptedResourceRequest:
        return await self._operation.execute(command, actor_id=self._principal.user_id)
