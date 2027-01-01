"""Request durable cleanup for expired environment leases."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.environments.delete_instance import (
    DeleteEnvironmentInstanceCommand,
    DeleteEnvironmentInstanceHandler,
)
from hub.application.interfaces.environments import EnvironmentInstanceRepository


class ExpireEnvironmentInstancesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    requested: int


class ExpireEnvironmentInstancesCommand(BaseModel, Command[ExpireEnvironmentInstancesResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="environments.instances.expire", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    limit: int = Field(default=100, ge=1, le=500)


@command_handler(ExpireEnvironmentInstancesCommand)
class ExpireEnvironmentInstancesHandler:
    def __init__(
        self,
        environments: EnvironmentInstanceRepository,
        delete_instance: DeleteEnvironmentInstanceHandler,
    ) -> None:
        self._environments = environments
        self._delete_instance = delete_instance

    async def execute(
        self, command: ExpireEnvironmentInstancesCommand
    ) -> ExpireEnvironmentInstancesResult:
        now = await self._environments.current_time()
        expired = await self._environments.expired(now=now, limit=command.limit)
        requested = 0
        for project_id, instance_id in expired:
            await self._delete_instance.execute(
                DeleteEnvironmentInstanceCommand(project_id=project_id, instance_id=instance_id)
            )
            requested += 1
        return ExpireEnvironmentInstancesResult(requested=requested)
