"""Commit preview acceptance in one fresh ACTION transaction."""

from dishka import AsyncContainer

from hub.application.environments.request_preview_environment import (
    PreviewEnvironmentAcceptance,
    PreviewEnvironmentAccepted,
    RequestPreviewEnvironmentCommand,
    ResolvedPreviewSource,
)
from hub.application.interfaces.environments import PreviewEnvironmentAcceptanceAccess
from hub.infra.facade import HubFacade
from identity.contracts import AuthenticatedPrincipal
from shared.infra.action import execute_in_action


class ActionPreviewEnvironmentAcceptance(PreviewEnvironmentAcceptanceAccess):
    def __init__(self, container: AsyncContainer, facade: HubFacade) -> None:
        self._container = container
        self._facade = facade

    async def accept(
        self,
        command: RequestPreviewEnvironmentCommand,
        source: ResolvedPreviewSource,
        *,
        principal: AuthenticatedPrincipal,
    ) -> PreviewEnvironmentAccepted:
        async def persist(action: AsyncContainer) -> PreviewEnvironmentAccepted:
            await self._facade._reauthorize_persistence(action, command, principal)
            operation = await action.get(PreviewEnvironmentAcceptance)
            return await operation.accept(command, source, actor_id=principal.user_id)

        return await execute_in_action(self._container, persist)
