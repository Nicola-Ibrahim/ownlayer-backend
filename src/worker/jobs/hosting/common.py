"""Shared support for durable hosting mutations."""

import re
from datetime import timedelta

from dishka import AsyncContainer
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.messages.hosting import (
    HostingConfigurationPublicationRequested,
    HostingDeliveryConfigurationRequested,
    HostingDeliveryDisconnectionRequested,
)
from hub.application.shared.errors import HubApplicationError, HubFailureKind
from hub.infra.persistence.database_time import database_now
from shared.infra.action import execute_in_action

_MANAGED_SECRET_NAMES = (
    "DEPLOYMENT_ENDPOINT_URL",
    "DEPLOY_SSH_HOST",
    "DEPLOY_SSH_PORT",
    "DEPLOY_SSH_USER",
    "DEPLOY_SSH_PRIVATE_KEY",
    "DEPLOY_SSH_HOST_KEY_FINGERPRINT",
)


async def _rearm(
    container: AsyncContainer,
    message: (
        HostingConfigurationPublicationRequested
        | HostingDeliveryConfigurationRequested
        | HostingDeliveryDisconnectionRequested
    ),
) -> None:
    async def rearm(action: AsyncContainer) -> None:
        outbox = await action.get(TransactionalOutbox)
        session = await action.get(AsyncSession)
        now = await database_now(session, clock="wall")
        await outbox.rearm(message, now=now, cooldown=timedelta(seconds=30))

    await execute_in_action(container, rearm)


def _operation_error(code: str, message: str, kind: HubFailureKind) -> HubApplicationError:
    return HubApplicationError(code, message, kind=kind)


def _error_code(value: str) -> str:
    return value if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value) else "provider_failure"
