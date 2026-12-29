"""Database connectivity and migration readiness for the API."""

from pathlib import Path
from typing import Literal, Protocol

from alembic.config import Config
from alembic.script import ScriptDirectory
from dishka import Provider, Scope, provide
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

ReadinessStatus = Literal["ready", "schema_not_ready", "database_unavailable"]


class ReadinessProbe(Protocol):
    async def inspect(self) -> ReadinessStatus: ...


class SQLAlchemyReadinessProbe(ReadinessProbe):
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        config_path = _find_alembic_config(Path(__file__), Path.cwd())
        self.revision = ScriptDirectory.from_config(Config(str(config_path))).get_current_head()

    async def inspect(self) -> ReadinessStatus:
        try:
            async with self.engine.connect() as connection:
                revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
        except SQLAlchemyError:
            return "database_unavailable"
        return "ready" if revision == self.revision else "schema_not_ready"


class ReadinessProvider(Provider):
    @provide(scope=Scope.APP)
    def readiness(self, engine: AsyncEngine) -> ReadinessProbe:
        return SQLAlchemyReadinessProbe(engine)


def _find_alembic_config(package_file: Path, working_directory: Path) -> Path:
    """Find the deployment Alembic config from source or installed package paths."""
    for location in (package_file.resolve().parent, working_directory.resolve()):
        for directory in (location, *location.parents):
            candidate = directory / "alembic.ini"
            if candidate.is_file():
                return candidate
    raise FileNotFoundError("Alembic configuration could not be located")
