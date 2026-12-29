"""Worker-owned technical state for server verification."""

from datetime import datetime
from typing import cast
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shared.db.base import Base
from shared.outbox.model import OutboxMessage


class WorkerBase(DeclarativeBase):
    """Worker-owned declarative metadata, isolated from Backend business tables."""

    metadata = MetaData(naming_convention=Base.metadata.naming_convention)


cast(Table, OutboxMessage.__table__).to_metadata(WorkerBase.metadata)


class ServerVerificationExecutionRow(WorkerBase):
    __tablename__ = "server_verification_executions"
    __table_args__ = (
        CheckConstraint("generation >= 0", name="generation_nonnegative"),
        CheckConstraint("expected_server_version >= 0", name="server_version_nonnegative"),
        CheckConstraint("attempts BETWEEN 0 AND 3", name="attempts_range"),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
            name="status_valid",
        ),
        CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        Index(
            "ix_worker_server_verification_due",
            "next_attempt_at",
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )

    operation_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    generation: Mapped[int] = mapped_column(Integer, primary_key=True)
    expected_server_version: Mapped[int] = mapped_column(Integer, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    claim_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    outcome: Mapped[str | None] = mapped_column(String(20))
    error_code: Mapped[str | None] = mapped_column(String(80))
    observations: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
