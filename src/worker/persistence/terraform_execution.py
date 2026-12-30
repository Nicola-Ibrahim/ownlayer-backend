"""Worker-owned technical state for Terraform plan and apply stages."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from worker.persistence.base import WorkerBase


class TerraformExecutionRow(WorkerBase):
    __tablename__ = "terraform_executions"
    __table_args__ = (
        CheckConstraint("generation >= 0", name="generation_nonnegative"),
        CheckConstraint("stack_revision >= 1", name="stack_revision_positive"),
        CheckConstraint("stack_version >= 1", name="stack_version_positive"),
        CheckConstraint("connection_version >= 0", name="connection_version_nonnegative"),
        CheckConstraint("attempts BETWEEN 0 AND 5", name="attempts_range"),
        CheckConstraint("stage IN ('plan', 'apply')", name="stage_valid"),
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
            "ix_worker_terraform_execution_due",
            "next_attempt_at",
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )

    run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    generation: Mapped[int] = mapped_column(Integer, primary_key=True)
    stage: Mapped[str] = mapped_column(String(16), primary_key=True)
    stack_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    stack_version: Mapped[int] = mapped_column(Integer, nullable=False)
    connection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    claim_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    outcome: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
