"""Commit preview acceptance in one fresh ACTION transaction."""

from dishka import AsyncContainer

from hub.application.environments.request_preview_environment import (
    PreviewEnvironmentAcceptance,
    PreviewEnvironmentAccepted,
    RequestPreviewEnvironmentCommand,
    ResolvedPreviewSource,
)
from hub.application.interfaces.environments import PreviewEnvironmentAcceptanceAccess
from hub.infra.authorization import authorize_protected_operation
from identity.contracts import AuthenticatedPrincipal
from shared.authorization.credentials import RequestCredentials
from shared.infra.action import execute_in_action


class ActionPreviewEnvironmentAcceptance(PreviewEnvironmentAcceptanceAccess):
    def __init__(self, container: AsyncContainer, credentials: RequestCredentials) -> None:
        self._container = container
        self._credentials = credentials

    async def accept(
        self,
        command: RequestPreviewEnvironmentCommand,
        source: ResolvedPreviewSource,
        *,
        principal: AuthenticatedPrincipal,
    ) -> PreviewEnvironmentAccepted:
        async def persist(action: AsyncContainer) -> PreviewEnvironmentAccepted:
            await authorize_protected_operation(
                action, command, principal=principal, credentials=self._credentials
            )
            operation = await action.get(PreviewEnvironmentAcceptance)
            return await operation.accept(command, source, actor_id=principal.user_id)

        return await execute_in_action(self._container, persist)
