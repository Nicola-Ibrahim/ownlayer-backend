"""Durable Build aggregate state and its owned immutable OCI artifact."""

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
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base, utc_now


class BuildRow(Base):
    __tablename__ = "builds"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')", name="status"
        ),
        CheckConstraint(
            "generation >= 1 AND version >= 0 AND attempts >= 0", name="generation_attempts"
        ),
        CheckConstraint(
            "source_commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'",
            name="source_commit_sha",
        ),
        CheckConstraint("configuration_digest ~ '^[0-9a-f]{64}$'", name="configuration_digest"),
        CheckConstraint("architecture ~ '^[a-z0-9_]{2,30}$'", name="architecture"),
        CheckConstraint(
            "dockerfile_path !~ '(^/|/$|//|(^|/)\\.\\.(/|$)|(^|/)\\.(/|$))' "
            "AND position(chr(92) in dockerfile_path) = 0 "
            "AND length(dockerfile_path) BETWEEN 1 AND 255",
            name="dockerfile_path",
        ),
        CheckConstraint(
            "build_context = '.' OR (build_context !~ '(^/|/$|//|(^|/)\\.\\.(/|$)|(^|/)\\.(/|$))' "
            "AND position(chr(92) in build_context) = 0 "
            "AND length(build_context) BETWEEN 1 AND 255 AND "
            "dockerfile_path LIKE build_context || '/%')",
            name="build_context",
        ),
        CheckConstraint("target_id ~ '^[a-z0-9][a-z0-9_-]{0,99}$'", name="target_id"),
        CheckConstraint(
            "execution_strategy IN ('hub_managed','customer_github_actions')",
            name="execution_strategy",
        ),
        CheckConstraint(
            "(execution_strategy = 'hub_managed' AND target_id <> 'github-actions') OR "
            "(execution_strategy = 'customer_github_actions' AND target_id = 'github-actions')",
            name="execution_strategy_target",
        ),
        CheckConstraint(
            "external_workflow_run_id IS NULL OR external_workflow_run_id ~ '^[0-9]{1,20}$'",
            name="external_workflow_run_id",
        ),
        CheckConstraint(
            "external_cancel_confirmed_at IS NULL OR (status = 'cancelled' AND "
            "execution_strategy = 'customer_github_actions' AND started_at IS NOT NULL AND "
            "external_cancel_confirmed_at >= completed_at)",
            name="external_cancel_confirmation",
        ),
        CheckConstraint(
            "(execution_strategy = 'hub_managed' AND external_workflow_run_id IS NULL) OR "
            "(execution_strategy = 'customer_github_actions' AND "
            "(status != 'succeeded' OR external_workflow_run_id IS NOT NULL))",
            name="external_run_strategy_state",
        ),
        CheckConstraint(
            "artifact_digest IS NULL OR artifact_digest ~ '^sha256:[0-9a-f]{64}$'",
            name="artifact_digest",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code ~ '^[a-z][a-z0-9_]{0,79}$'",
            name="failure_code",
        ),
        CheckConstraint(
            "(status = 'succeeded' AND artifact_id IS NOT NULL AND artifact_digest IS NOT NULL "
            "AND artifact_registry IS NOT NULL AND artifact_repository IS NOT NULL "
            "AND artifact_created_at IS NOT NULL AND failure_code IS NULL) OR "
            "(status != 'succeeded' AND artifact_id IS NULL AND artifact_digest IS NULL "
            "AND artifact_registry IS NULL AND artifact_repository IS NULL "
            "AND artifact_created_at IS NULL)",
            name="artifact_lifecycle",
        ),
        CheckConstraint(
            "(status = 'queued' AND started_at IS NULL AND completed_at IS NULL "
            "AND provider_reference IS NULL AND failure_code IS NULL) OR "
            "(status = 'running' AND started_at IS NOT NULL AND completed_at IS NULL "
            "AND provider_reference IS NOT NULL AND failure_code IS NULL) OR "
            "(status = 'succeeded' AND started_at IS NOT NULL AND completed_at IS NOT NULL "
            "AND provider_reference IS NOT NULL) OR "
            "(status = 'failed' AND started_at IS NOT NULL AND completed_at IS NOT NULL "
            "AND provider_reference IS NOT NULL AND failure_code IS NOT NULL) OR "
            "(status = 'cancelled' AND completed_at IS NOT NULL AND failure_code IS NULL)",
            name="lifecycle_state",
        ),
        CheckConstraint(
            "(status = 'running' AND execution_strategy = 'hub_managed' "
            "AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) OR "
            "(status = 'running' AND execution_strategy = 'customer_github_actions' "
            "AND claim_token IS NULL AND claim_expires_at IS NULL) OR "
            "(status != 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="worker_claim_state",
        ),
        CheckConstraint(
            "claim_expires_at IS NULL OR claim_expires_at > started_at",
            name="worker_claim_expiry",
        ),
        ForeignKeyConstraint(
            ["project_id", "repository_id"],
            ["connected_repositories.project_id", "connected_repositories.id"],
            ondelete="RESTRICT",
            name="fk_build_project_repository",
        ),
        ForeignKeyConstraint(
            ["project_id", "service_id", "repository_id"],
            ["services.project_id", "services.id", "services.repository_id"],
            ondelete="RESTRICT",
            name="fk_build_service_configuration",
        ),
        CheckConstraint(
            "(service_id IS NULL AND service_configuration_revision IS NULL "
            "AND service_configuration IS NULL) OR "
            "(service_id IS NOT NULL AND service_configuration_revision >= 1 "
            "AND service_configuration IS NOT NULL)",
            name="service_configuration_state",
        ),
        CheckConstraint(
            "(requester_id IS NULL AND request_key IS NULL AND request_fingerprint IS NULL) OR "
            "(requester_id IS NOT NULL AND request_key IS NOT NULL "
            "AND request_fingerprint IS NOT NULL)",
            name="request_idempotency_state",
        ),
        UniqueConstraint("project_id", "repository_id", "id", name="uq_build_scope_identity"),
        UniqueConstraint(
            "repository_id", "external_workflow_run_id", name="uq_builds_repository_external_run"
        ),
        Index("ix_builds_project_created", "project_id", "created_at"),
        Index("ix_builds_repository_status", "repository_id", "status"),
        Index("ix_builds_external_recovery", "execution_strategy", "status", "created_at"),
        Index("ix_builds_status_claim_expiry_created", "status", "claim_expires_at", "created_at"),
        Index(
            "uq_builds_request_key",
            "project_id",
            "requester_id",
            "request_key",
            unique=True,
            postgresql_where=text("request_key IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"))
    repository_id: Mapped[UUID] = mapped_column(
        ForeignKey("connected_repositories.id", ondelete="RESTRICT")
    )
    service_id: Mapped[UUID | None] = mapped_column()
    service_configuration_revision: Mapped[int | None] = mapped_column(Integer)
    service_configuration: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True)
    )
    requester_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    request_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_id: Mapped[str] = mapped_column(String(100))
    execution_strategy: Mapped[str] = mapped_column(
        String(32), default="hub_managed", server_default="hub_managed"
    )
    external_workflow_run_id: Mapped[str | None] = mapped_column(String(20))
    external_cancel_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_commit_sha: Mapped[str] = mapped_column(String(64))
    configuration_digest: Mapped[str] = mapped_column(String(64))
    architecture: Mapped[str] = mapped_column(String(30))
    dockerfile_path: Mapped[str] = mapped_column(String(255), default="Dockerfile")
    build_context: Mapped[str] = mapped_column(String(255), default=".")
    status: Mapped[str] = mapped_column(String(20))
    generation: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_reference: Mapped[str | None] = mapped_column(String(255))
    claim_token: Mapped[UUID | None]
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    artifact_id: Mapped[UUID | None]
    artifact_registry: Mapped[str | None] = mapped_column(String(255))
    artifact_repository: Mapped[str | None] = mapped_column(String(512))
    artifact_digest: Mapped[str | None] = mapped_column(String(71))
    artifact_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(80))


class BuildRetryRequestRow(Base):
    __tablename__ = "build_retry_requests"
    __table_args__ = (
        CheckConstraint("generation >= 2", name="generation"),
        ForeignKeyConstraint(
            ["project_id", "build_id"],
            ["builds.project_id", "builds.id"],
            ondelete="CASCADE",
            name="fk_build_retry_request_build",
        ),
        UniqueConstraint(
            "project_id", "requester_id", "build_id", "request_key", name="request_key"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column()
    build_id: Mapped[UUID] = mapped_column()
    requester_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    request_key: Mapped[str] = mapped_column(String(128))
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    generation: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class BuildExecutionLogRow(Base):
    __tablename__ = "build_execution_logs"
    __table_args__ = (
        CheckConstraint("generation >= 1", name="generation"),
        CheckConstraint("octet_length(content) <= 65536", name="content_size"),
        ForeignKeyConstraint(
            ["build_id"], ["builds.id"], ondelete="CASCADE", name="fk_build_execution_log_build"
        ),
    )

    build_id: Mapped[UUID] = mapped_column(primary_key=True)
    generation: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
