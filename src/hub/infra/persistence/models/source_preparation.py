"""Durable source inspection operations requested by project members."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base, utc_now


class SourcePreparationRow(Base):
    __tablename__ = "source_preparations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
            name="status_value",
        ),
        CheckConstraint(
            "generation >= 1 AND version >= 0 AND attempts BETWEEN 0 AND 3", name="counter_state"
        ),
        CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        CheckConstraint(
            "(status = 'succeeded' AND inspection IS NOT NULL) "
            "OR (status <> 'succeeded' AND inspection IS NULL)",
            name="inspection_state",
        ),
        CheckConstraint(
            "(status IN ('succeeded', 'failed', 'cancelled') AND completed_at IS NOT NULL) "
            "OR (status IN ('pending', 'running') AND completed_at IS NULL)",
            name="completion_state",
        ),
        ForeignKeyConstraint(
            ["project_id", "repository_id"],
            ["connected_repositories.project_id", "connected_repositories.id"],
            ondelete="CASCADE",
            name="fk_source_preparation_repository_project",
        ),
        Index("ix_source_preparations_project_created", "project_id", "created_at"),
        UniqueConstraint("project_id", "id", name="uq_source_preparations_project_id"),
        Index(
            "uq_source_preparations_active_repository",
            "project_id",
            "repository_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    repository_id: Mapped[UUID] = mapped_column()
    requested_ref: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20))
    generation: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None] = mapped_column(nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    inspection: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    failure_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    application_module: Mapped[str | None] = mapped_column(String(255), nullable=True)
    dependency_manifest_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
