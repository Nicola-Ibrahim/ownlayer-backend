"""PostgreSQL advisory guards for external resource effects."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from worker.application.interfaces.delivery import DeploymentEffectGuard


class PostgresResourceEffectGuard:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    @asynccontextmanager
    async def __call__(self, resource_id: UUID) -> AsyncGenerator[bool, None]:
        key = resource_id.int % (2**63 - 1)
        async with self.engine.connect() as connection:
            # Keep the session-level advisory lock on a one-off connection instead
            # of returning it to the worker's application pool after the effect.
            await connection.run_sync(lambda sync_connection: sync_connection.detach())
            acquired = await connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
            )
            await connection.commit()
            try:
                yield bool(acquired)
            finally:
                if acquired:
                    try:
                        await connection.execute(
                            text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                        )
                        await connection.commit()
                    except BaseException:
                        await connection.invalidate()
                        raise


class PostgresDeploymentEffectGuard(DeploymentEffectGuard):
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    @asynccontextmanager
    async def __call__(self, deployment_id: UUID) -> AsyncGenerator[bool, None]:
        key = deployment_id.int % (2**63 - 1)
        async with self.engine.connect() as connection:
            await connection.run_sync(lambda sync_connection: sync_connection.detach())
            acquired = await connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
            )
            await connection.commit()
            try:
                yield bool(acquired)
            finally:
                if acquired:
                    try:
                        await connection.execute(
                            text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                        )
                        await connection.commit()
                    except BaseException:
                        await connection.invalidate()
                        raise
