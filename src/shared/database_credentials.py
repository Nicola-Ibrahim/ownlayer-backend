"""Field shape serialized into encrypted persisted credentials shared by Hub and Worker."""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["DatabaseCredentials"]


@dataclass(frozen=True, slots=True)
class DatabaseCredentials:
    user: str
    database: str
    password: str = field(repr=False)
    administrator_password: str = field(repr=False)
