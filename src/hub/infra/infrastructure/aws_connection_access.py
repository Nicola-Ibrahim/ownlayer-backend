"""Persist customer AWS connection state in short ACTION transactions."""

from datetime import datetime
from typing import cast

from dishka import AsyncContainer

from hub.application.interfaces.infrastructure import (
    AwsCustomerConnectionAccess,
    AwsCustomerConnectionRepository,
)
from hub.domain.infrastructure.aws_connection import AwsCustomerConnection
from shared.infra.action import execute_in_action


class ActionAwsCustomerConnectionAccess(AwsCustomerConnectionAccess):
    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    async def current_time(self) -> datetime:
        async def read(action: AsyncContainer) -> datetime:
            repository = cast(
                AwsCustomerConnectionRepository,
                await action.get(AwsCustomerConnectionRepository),
            )
            return await repository.current_time()

        return await execute_in_action(self._container, read)

    async def add(self, connection: AwsCustomerConnection) -> bool:
        async def persist(action: AsyncContainer) -> bool:
            repository = cast(
                AwsCustomerConnectionRepository,
                await action.get(AwsCustomerConnectionRepository),
            )
            return await repository.add(connection)

        return await execute_in_action(self._container, persist)
