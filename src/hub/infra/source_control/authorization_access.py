"""Coordinate GitHub authorization persistence through short ACTION scopes."""

from datetime import datetime
from typing import Any, cast
from uuid import UUID

from dishka import AsyncContainer

from hub.application.interfaces.source_control import (
    GitHubAuthorizationAccess,
    GitHubAuthorizationAttemptStore,
    GitHubConnectionAttempt,
    SourceControlConnectionRepository,
)
from hub.application.source_control.connections.authorization_attempts import (
    invalid_github_state,
    load_github_attempt,
)
from hub.domain.source_control.connection import SourceControlConnection
from hub.infra.authorization import authorize_protected_operation
from identity.contracts import AuthenticatedPrincipal
from shared.authorization.credentials import RequestCredentials
from shared.infra.action import execute_in_action
from shared.mediator import Command, Query


class ActionGitHubAuthorizationAccess(GitHubAuthorizationAccess):
    """Use action-scoped authorization repositories one operation at a time."""

    def __init__(self, container: AsyncContainer, credentials: RequestCredentials) -> None:
        self._container = container
        self._credentials = credentials

    async def load_attempt(
        self,
        principal: AuthenticatedPrincipal,
        *,
        project_id: UUID,
        state: str,
        now: datetime,
    ) -> GitHubConnectionAttempt:
        async def read(action: AsyncContainer) -> GitHubConnectionAttempt:
            attempts = await action.get(GitHubAuthorizationAttemptStore)
            return await load_github_attempt(
                attempts,
                principal,
                project_id=project_id,
                state=state,
                now=now,
            )

        return await execute_in_action(self._container, read)

    async def transition_attempt(
        self,
        principal: AuthenticatedPrincipal,
        operation: Command[Any] | Query[Any],
        *,
        project_id: UUID,
        state: str,
        now: datetime,
        expected_status: str,
        attempt: GitHubConnectionAttempt,
    ) -> GitHubConnectionAttempt:
        async def transition(action: AsyncContainer) -> GitHubConnectionAttempt:
            await authorize_protected_operation(
                action, operation, principal=principal, credentials=self._credentials
            )
            attempts = await action.get(GitHubAuthorizationAttemptStore)
            current = await load_github_attempt(
                attempts,
                principal,
                project_id=project_id,
                state=state,
                now=now,
            )
            if current.status != expected_status or attempt.state_digest != current.state_digest:
                raise invalid_github_state()
            await attempts.update_connection_attempt(attempt)
            return attempt

        return await execute_in_action(self._container, transition)

    async def complete_attempt(
        self,
        principal: AuthenticatedPrincipal,
        operation: Command[Any] | Query[Any],
        state_digest: str,
    ) -> None:
        async def complete(action: AsyncContainer) -> None:
            await authorize_protected_operation(
                action, operation, principal=principal, credentials=self._credentials
            )
            attempts = await action.get(GitHubAuthorizationAttemptStore)
            await attempts.complete_connection_attempt(state_digest)

        await execute_in_action(self._container, complete)

    async def get_connection_by_account(
        self,
        *,
        project_id: UUID,
        provider: str,
        account_id: int,
        account_login: str,
    ) -> SourceControlConnection | None:
        async def read(action: AsyncContainer) -> SourceControlConnection | None:
            connections = cast(
                SourceControlConnectionRepository,
                await action.get(SourceControlConnectionRepository),
            )
            return await connections.get_connection_by_account(
                project_id=project_id,
                provider=provider,
                account_id=account_id,
                account_login=account_login,
            )

        return await execute_in_action(self._container, read)

    async def persist_authorized_connection(
        self,
        principal: AuthenticatedPrincipal,
        operation: Command[Any] | Query[Any],
        *,
        project_id: UUID,
        state: str,
        now: datetime,
        integration: SourceControlConnection,
    ) -> bool:
        async def persist(action: AsyncContainer) -> bool:
            await authorize_protected_operation(
                action, operation, principal=principal, credentials=self._credentials
            )
            attempts = await action.get(GitHubAuthorizationAttemptStore)
            connections = cast(
                SourceControlConnectionRepository,
                await action.get(SourceControlConnectionRepository),
            )
            current = await load_github_attempt(
                attempts,
                principal,
                project_id=project_id,
                state=state,
                now=now,
            )
            if current.status != "verifying_user":
                raise invalid_github_state()
            if (
                integration.project_id != current.project_id
                or integration.connected_by != current.user_id
                or integration.installation_id != current.installation_id
                or integration.account_id != current.account_id
                or integration.account_login != current.account_login
            ):
                raise invalid_github_state()
            connected = await connections.connect_source_control(integration=integration, now=now)
            await attempts.complete_connection_attempt(current.state_digest)
            return connected

        return await execute_in_action(self._container, persist)
