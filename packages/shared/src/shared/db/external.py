"""Optional externally managed database engine for application composition."""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine


@dataclass(frozen=True)
class ExternalDatabase:
    engine: AsyncEngine | None = None
