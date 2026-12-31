"""Worker-owned database dependency wiring without Backend transaction scopes."""

from collections.abc import AsyncIterator

from dishka import Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from shared.db.engine import create_async_database_engine
from shared.db.external import ExternalDatabase
from worker.settings import WorkerDatabaseSettings


class WorkerDatabaseProvider(Provider):
    @provide(scope=Scope.APP)
    async def engine(
        self, settings: WorkerDatabaseSettings, external: ExternalDatabase
    ) -> AsyncIterator[AsyncEngine]:
        engine = external.engine or create_async_database_engine(
            settings.database_url.get_secret_value(),
            settings.database_connect_timeout,
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_timeout=settings.database_pool_timeout,
            pool_recycle=settings.database_pool_recycle_seconds,
        )
        try:
            yield engine
        finally:
            if external.engine is None:
                await engine.dispose()

    @provide(scope=Scope.APP)
    def sessions(self, engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
        return async_sessionmaker(engine, expire_on_commit=False)

    @provide(scope=Scope.ACTION)
    async def session(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session
