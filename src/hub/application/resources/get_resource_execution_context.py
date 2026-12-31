"""Authorize a narrow, short lived Worker context for one resource operation."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, SecretStr

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.provisioning import ResourceCredentialCipher
from hub.application.interfaces.resources import ResourceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.resources.specification import DatabaseSpecification, VirtualMachineSpecification
from ownlayer_contracts.resources import (
    DatabaseExecutionSpecification,
    ResourceExecutionContext,
    ResourceExecutionContextRequest,
    ResourceExecutionSpecification,
    VirtualMachineExecutionSpecification,
)


class GetResourceExecutionContextCommand(BaseModel, Command[ResourceExecutionContext]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.operation.context", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    request: ResourceExecutionContextRequest


@command_handler(GetResourceExecutionContextCommand)
class GetResourceExecutionContextHandler:
    def __init__(
        self,
        resources: ResourceRepository,
        cipher: ResourceCredentialCipher | None,
    ) -> None:
        self._resources = resources
        self._cipher = cipher

    async def execute(
        self, command: GetResourceExecutionContextCommand
    ) -> ResourceExecutionContext:
        facts = await self._resources.find_execution(command.request.operation_id)
        if facts is None:
            raise HubApplicationError(
                "resource_operation_not_found",
                "Resource operation is unavailable",
                kind="not_found",
            )
        resource, operation = facts.resource, facts.operation
        now = await self._resources.current_time()
        current_generation = (
            resource.deletion_generation if operation.action == "delete" else resource.generation
        )
        if (
            operation.status not in {"pending", "running"}
            or operation.resource_generation != current_generation
            or now >= operation.deadline_at
            or (operation.status == "pending" and operation.next_attempt_at > now)
        ):
            raise HubApplicationError(
                "resource_operation_obsolete",
                "Resource operation is no longer executable",
                kind="conflict",
            )

        specification = resource.specification
        worker_specification: ResourceExecutionSpecification
        if isinstance(specification, DatabaseSpecification):
            worker_specification = DatabaseExecutionSpecification(
                kind="database",
                template_id=specification.template_id,
                version=specification.version,
                target_id=specification.target_id,
                size_id=specification.size_id,
                cpu_millis=specification.cpu_millis,
                memory_bytes=specification.memory_bytes,
                storage_bytes=specification.storage_bytes,
            )
        elif isinstance(specification, VirtualMachineSpecification):
            worker_specification = VirtualMachineExecutionSpecification(
                kind="virtual_machine",
                template_id=specification.template_id,
                version=specification.version,
                target_id=specification.target_id,
                size_id=specification.size_id,
                cpu_millis=specification.cpu_millis,
                memory_bytes=specification.memory_bytes,
                storage_bytes=specification.storage_bytes,
                image_id=specification.image_id,
                image_owner_id=specification.image_owner_id,
                network_profile_id=specification.network_profile_id,
            )
        else:
            raise HubApplicationError(
                "resource_specification_unsupported",
                "Resource specification is not executable",
                kind="conflict",
            )

        credentials = None
        if operation.action != "delete" and isinstance(specification, DatabaseSpecification):
            if self._cipher is None:
                raise HubApplicationError(
                    "credentials_unavailable", "Resource access is unavailable", kind="unavailable"
                )
            stored = await self._resources.connection(
                project_id=resource.project_id, resource_id=resource.id
            )
            if stored is None:
                raise HubApplicationError(
                    "credentials_unavailable", "Resource access is unavailable", kind="conflict"
                )
            credentials = self._cipher.decrypt(stored.resource_id, stored.ciphertext, stored.key_id)

        return ResourceExecutionContext(
            operation_id=operation.id,
            resource_id=resource.id,
            installation_id=resource.installation_id,
            generation=operation.resource_generation,
            attempt=operation.attempts,
            next_attempt_at=operation.next_attempt_at,
            deadline_at=operation.deadline_at,
            action=operation.action,
            target_id=specification.target_id,
            specification=worker_specification,
            provider_id=resource.provider_id,
            database_user=None if credentials is None else credentials.user,
            database_name=None if credentials is None else credentials.database,
            database_password=(None if credentials is None else SecretStr(credentials.password)),
            database_administrator_password=(
                None if credentials is None else SecretStr(credentials.administrator_password)
            ),
        )
