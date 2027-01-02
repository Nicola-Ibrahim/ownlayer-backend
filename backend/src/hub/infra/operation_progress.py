"""PostgreSQL-backed operation progress adapter for HTTP consumers."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import psycopg
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine

from backend_core.result import Result
from hub.application.resources.get_resource_operation import (
    GetResourceOperationQuery,
    GetResourceOperationResult,
    OperationProgressReader,
    OperationProgressSubscription,
)
from hub.infra.facade import HubFacade as HubFacade
from shared.db.settings import DatabaseSettings


class CurrentOperationProgressReader(OperationProgressReader):
    """Read authorized snapshots and wait on committed PostgreSQL notifications."""

    def __init__(self, module: HubFacade, engine: AsyncEngine, settings: DatabaseSettings) -> None:
        self._module = module
        self._engine = engine
        self._connect_timeout = settings.database_connect_timeout

    async def read(
        self,
        project_id: UUID,
        operation_id: UUID,
    ) -> Result[GetResourceOperationResult]:
        query = GetResourceOperationQuery(project_id=project_id, operation_id=operation_id)
        return await self._module.query(query)

    async def updates(
        self, project_id: UUID, operation_id: UUID
    ) -> AsyncGenerator[Result[GetResourceOperationResult]]:
        async with self.subscribe(project_id, operation_id) as subscription:
            while True:
                await subscription.wait(2.0)
                result = await self.read(project_id, operation_id)
                yield result
                if result.is_fail:
                    return

    @asynccontextmanager
    async def subscribe(
        self, project_id: UUID, operation_id: UUID
    ) -> AsyncIterator[OperationProgressSubscription]:
        """LISTEN before the initial state read, avoiding a missed-update race."""
        dsn = URL.create(
            "postgresql",
            username=self._engine.url.username,
            password=self._engine.url.password,
            host=self._engine.url.host,
            port=self._engine.url.port,
            database=self._engine.url.database,
            query=self._engine.url.query,
        ).render_as_string(hide_password=False)
        connection: psycopg.AsyncConnection | None = None
        try:
            connection = await psycopg.AsyncConnection.connect(
                dsn, connect_timeout=self._connect_timeout
            )
            await connection.execute("LISTEN operation_state_changed")
            await connection.commit()
        except psycopg.Error, OSError:
            if connection is not None:
                await connection.close()
            yield _PollingOperationProgressSubscription()
            return

        assert connection is not None
        async with connection:
            subscription = _PostgresOperationProgressSubscription(operation_id)
            listener = asyncio.create_task(_consume_notifications(connection, subscription))
            try:
                yield subscription
            finally:
                listener.cancel()
                try:
                    await listener
                except asyncio.CancelledError:
                    pass


class _PostgresOperationProgressSubscription(OperationProgressSubscription):
    def __init__(self, operation_id: UUID) -> None:
        self._operation_id = str(operation_id)
        self._changed = asyncio.Event()

    async def wait(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self._changed.wait(), timeout=timeout)
        except TimeoutError:
            return False
        self._changed.clear()
        return True

    def notify(self, payload: str) -> None:
        if payload == self._operation_id:
            self._changed.set()


async def _consume_notifications(
    connection: psycopg.AsyncConnection,
    subscription: _PostgresOperationProgressSubscription,
) -> None:
    try:
        async for notification in connection.notifies():
            subscription.notify(notification.payload)
    except psycopg.Error, OSError:
        # The SSE loop continues bounded state reads if the listener disconnects.
        return


class _PollingOperationProgressSubscription(OperationProgressSubscription):
    """Bounded polling fallback when PostgreSQL notifications are unavailable."""

    async def wait(self, timeout: float) -> bool:
        await asyncio.sleep(timeout)
        return False
