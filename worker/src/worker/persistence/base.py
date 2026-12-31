"""Worker-owned ORM metadata, isolated from Backend business tables."""

from typing import cast

from sqlalchemy import MetaData, Table
from sqlalchemy.orm import DeclarativeBase

from shared.db.base import Base
from shared.outbox.model import OutboxMessage


class WorkerBase(DeclarativeBase):
    metadata = MetaData(naming_convention=Base.metadata.naming_convention)


cast(Table, OutboxMessage.__table__).to_metadata(WorkerBase.metadata)
