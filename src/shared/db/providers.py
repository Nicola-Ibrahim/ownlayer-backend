"""Shared PostgreSQL engine, session and transaction providers."""

from collections.abc import AsyncIterator
from dataclasses import dataclass

from dishka import Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from shared.application.interfaces.readiness import ReadinessProbe
from shared.application.interfaces.unit_of_work import UnitOfWork
from shared.db.engine import create_async_database_engine
from shared.db.readiness import SQLAlchemyReadinessProbe
from shared.db.settings import DatabaseSettings
from shared.db.unit_of_work import SQLAlchemyUnitOfWork


@dataclass(frozen=True)
class ExternalDatabase:
    engine: AsyncEngine | None = None


class DatabaseProvider(Provider):
    @provide(scope=Scope.APP)
    async def engine(
        self, settings: DatabaseSettings, external: ExternalDatabase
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
        # An action owns one database session; HTTP requests may open many actions,
        # including short actions used before a long-lived SSE response begins.
        async with sessions() as session:
            yield session

    unit = provide(SQLAlchemyUnitOfWork, provides=UnitOfWork, scope=Scope.ACTION)

    @provide(scope=Scope.APP)
    def readiness(self, engine: AsyncEngine) -> ReadinessProbe:
        return SQLAlchemyReadinessProbe(engine)
