"""Shared checks for durable GitHub source operations."""

import re
from datetime import timedelta

from dishka import AsyncContainer
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.messages import HubMessage
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository_creation import PrivateRepositoryCreation
from hub.domain.source_control.source_import import SourceImport
from hub.infra.persistence.database_time import database_now
from shared.infra.action import execute_in_action


def same_connection(
    operation: PrivateRepositoryCreation | SourceImport,
    connection: SourceControlConnection | None,
) -> bool:
    return bool(
        connection is not None
        and connection.connected
        and connection.provider is SourceControlProvider.GITHUB
        and connection.installation_id == operation.installation_id
        and connection.account_login.casefold() == operation.account_login.casefold()
        and connection.github_user_id == operation.github_user_id
        and connection.github_user_login == operation.github_user_login
    )


def safe_error_code(value: str) -> str:
    return value if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value) else "provider_failure"


async def rearm(container: AsyncContainer, message: HubMessage) -> None:
    async def action(scope: AsyncContainer) -> None:
        outbox = await scope.get(TransactionalOutbox)
        session = await scope.get(AsyncSession)
        now = await database_now(session, clock="wall")
        await outbox.rearm(message, now=now, cooldown=timedelta(seconds=30))

    await execute_in_action(container, action)
