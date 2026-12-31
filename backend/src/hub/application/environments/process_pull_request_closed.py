"""Persist cleanup intent for preview environments whose pull request closed."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.outbox import TransactionalOutbox
from ownlayer_contracts.delivery import (
    cleanup_pull_request_preview,
)


class PullRequestPreviewCleanupQueued(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    delivery_id: UUID


class ProcessPullRequestClosedCommand(BaseModel, Command[PullRequestPreviewCleanupQueued]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="environments.preview.pull_request.closed",
        resource="system",
        mode="internal",
    )

    provider_repository_id: str = Field(pattern=r"^[1-9][0-9]{0,19}$")
    pull_request_number: int = Field(gt=0)
    delivery_id: UUID


@command_handler(ProcessPullRequestClosedCommand)
class ProcessPullRequestClosedHandler:
    def __init__(self, outbox: TransactionalOutbox) -> None:
        self._outbox = outbox

    async def execute(
        self, command: ProcessPullRequestClosedCommand
    ) -> PullRequestPreviewCleanupQueued:
        await self._outbox.schedule(
            cleanup_pull_request_preview(
                provider_repository_id=command.provider_repository_id,
                pull_request_number=command.pull_request_number,
                delivery_id=command.delivery_id,
            )
        )
        return PullRequestPreviewCleanupQueued(delivery_id=command.delivery_id)
