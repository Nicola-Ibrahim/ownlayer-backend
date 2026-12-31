from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.resources import ResourceRepository
from hub.application.resources.get_resource import GetResourceResult
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import LeaseViolation, TransitionViolation
from hub.domain.resources.resource import ResourceRevision, ResourceRevisionConflict


class RenewResourceLeaseCommand(BaseModel, Command[GetResourceResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.lease.renew", resource="resource"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    resource_id: UUID
    expected_revision: int
    expires_at: datetime


@command_handler(RenewResourceLeaseCommand)
class RenewResourceLeaseHandler:
    def __init__(self, repository: ResourceRepository) -> None:
        self.repository = repository

    async def execute(self, command: RenewResourceLeaseCommand) -> GetResourceResult:
        resource = await self.repository.get_for_update(
            resource_id=command.resource_id, project_id=command.project_id
        )
        now = await self.repository.current_time()
        try:
            renewed = resource.renew(
                expected_revision=ResourceRevision(command.expected_revision),
                requested_expiry=command.expires_at,
                now=now,
            )
        except ResourceRevisionConflict as error:
            raise HubApplicationError(
                "revision_conflict", "Resource changed; refresh before retrying", kind="conflict"
            ) from error
        except (LeaseViolation, TransitionViolation) as error:
            raise HubApplicationError("invalid_lease", error.message, kind="conflict") from error
        await self.repository.save_renewal(renewed)
        return GetResourceResult(
            id=renewed.id,
            project_id=renewed.project_id,
            environment_id=renewed.environment_id,
            owner_id=renewed.owner_id,
            display_name=renewed.name.value,
            template_id=renewed.specification.template_id,
            target_id=renewed.specification.target_id,
            size_id=renewed.specification.size_id,
            desired_state=renewed.desired_state.value,
            status=renewed.status.value,
            revision=renewed.revision,
            created_at=renewed.created_at,
            expires_at=renewed.lease.expires_at,
            failure_code=renewed.failure_code,
        )
