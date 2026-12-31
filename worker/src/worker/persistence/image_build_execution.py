"""Worker-owned technical state for immutable image build executions."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from worker.persistence.base import WorkerBase


class ImageBuildExecutionRow(WorkerBase):
    __tablename__ = "worker_image_build_executions"
    __table_args__ = (
        CheckConstraint("generation >= 1", name="generation_positive"),
        CheckConstraint("expected_version >= 0", name="version_nonnegative"),
        CheckConstraint("attempt >= 0", name="attempt_nonnegative"),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')", name="status_valid"
        ),
        CheckConstraint(
            "execution_strategy IN ('hub_managed', 'customer_github_actions')",
            name="execution_strategy_valid",
        ),
        CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        Index(
            "ix_worker_image_build_executions_due",
            "next_attempt_at",
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )

    build_id: Mapped[UUID] = mapped_column(primary_key=True)
    generation: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[UUID] = mapped_column(nullable=False)
    expected_version: Mapped[int] = mapped_column(Integer, nullable=False)
    execution_strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None]
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(80))
    workflow_run_id: Mapped[str | None] = mapped_column(String(20))
    workflow_dispatch_started: Mapped[bool] = mapped_column(default=False, nullable=False)
    cancellation_requested: Mapped[bool] = mapped_column(default=False, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
