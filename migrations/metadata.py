"""Aggregate ORM metadata for Alembic schema operations."""

from sqlalchemy import MetaData

from shared.infra.persistence.metadata import registered_metadata as _registered_metadata


def registered_metadata() -> MetaData:
    """Return the authoritative shared schema metadata for Alembic."""
    return _registered_metadata()
