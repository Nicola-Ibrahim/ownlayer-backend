"""Persist customer AWS connection state in short ACTION transactions."""

from typing import Any, cast

from dishka import AsyncContainer

from hub.application.interfaces.infrastructure import (
    AwsCustomerConnectionAccess,
    AwsCustomerConnectionRepository,
)
from hub.domain.infrastructure.aws_connection import AwsCustomerConnection
from hub.infra.authorization import authorize_protected_operation
from identity.contracts import AuthenticatedPrincipal
from shared.authorization.credentials import RequestCredentials
from shared.infra.action import execute_in_action
from shared.mediator import Command, Query


class ActionAwsCustomerConnectionAccess(AwsCustomerConnectionAccess):
    def __init__(self, container: AsyncContainer, credentials: RequestCredentials) -> None:
        self._container = container
        self._credentials = credentials

    async def add(
        self,
        connection: AwsCustomerConnection,
        *,
        principal: AuthenticatedPrincipal,
        operation: Command[Any] | Query[Any],
    ) -> bool:
        async def persist(action: AsyncContainer) -> bool:
            await authorize_protected_operation(
                action, operation, principal=principal, credentials=self._credentials
            )
            repository = cast(
                AwsCustomerConnectionRepository,
                await action.get(AwsCustomerConnectionRepository),
            )
            return await repository.add(connection)

        return await execute_in_action(self._container, persist)
