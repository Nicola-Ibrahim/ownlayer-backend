"""Commit preview acceptance in one fresh ACTION transaction."""

from uuid import UUID

from dishka import AsyncContainer

from hub.application.environments.request_preview_environment import (
    PreviewEnvironmentAcceptance,
    PreviewEnvironmentAccepted,
    RequestPreviewEnvironmentCommand,
    ResolvedPreviewSource,
)
from hub.application.interfaces.environments import PreviewEnvironmentAcceptanceAccess
from shared.infra.action import execute_in_action


class ActionPreviewEnvironmentAcceptance(PreviewEnvironmentAcceptanceAccess):
    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    async def accept(
        self,
        command: RequestPreviewEnvironmentCommand,
        source: ResolvedPreviewSource,
        *,
        actor_id: UUID,
    ) -> PreviewEnvironmentAccepted:
        async def persist(action: AsyncContainer) -> PreviewEnvironmentAccepted:
            operation = await action.get(PreviewEnvironmentAcceptance)
            return await operation.accept(command, source, actor_id=actor_id)

        return await execute_in_action(self._container, persist)
