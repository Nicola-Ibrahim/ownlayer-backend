"""Persist Hub-managed deployments and environment-instance associations."""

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

from shared.infra.persistence.base import Base


class DeploymentRow(Base):
    __tablename__ = "deployments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('requested','deploying','verifying','ready','failed','cancelled',"
            "'deleting','deleted')",
            name="status",
        ),
        CheckConstraint("generation >= 1 AND version >= 0 AND attempts >= 0", name="lifecycle"),
        CheckConstraint(
            "(requester_id IS NULL AND request_kind IS NULL AND request_key IS NULL "
            "AND request_fingerprint IS NULL) OR "
            "(requester_id IS NOT NULL AND request_kind IS NOT NULL AND request_key IS NOT NULL "
            "AND request_fingerprint IS NOT NULL)",
            name="request_idempotency_state",
        ),
        CheckConstraint(
            "(execution_strategy = 'customer_github_actions' AND claim_token IS NULL "
            "AND claim_expires_at IS NULL) OR (execution_strategy = 'hub_managed' AND "
            "((status <> 'deploying' AND claim_token IS NULL AND claim_expires_at IS NULL) OR "
            "(claim_token IS NOT NULL AND claim_expires_at IS NOT NULL AND "
            "status IN ('deploying','verifying','deleting'))))",
            name="worker_claim",
        ),
        CheckConstraint(
            "execution_strategy IN ('hub_managed','customer_github_actions')",
            name="execution_strategy",
        ),
        CheckConstraint(
            "(execution_strategy = 'hub_managed' AND project_environment_id IS NULL "
            "AND external_workflow_run_id IS NULL AND next_observation_at IS NULL) OR "
            "(execution_strategy = 'customer_github_actions' AND environment_id IS NULL "
            "AND project_environment_id IS NOT NULL AND "
            "(external_workflow_run_id IS NULL OR external_workflow_run_id ~ '^[0-9]{1,20}$'))",
            name="execution_strategy_state",
        ),
        CheckConstraint(
            "(environment_id IS NOT NULL AND project_environment_id IS NULL) OR "
            "(environment_id IS NULL AND project_environment_id IS NOT NULL)",
            name="environment_reference",
        ),
        CheckConstraint(
            "next_observation_at IS NULL OR "
            "(execution_strategy = 'customer_github_actions' "
            "AND status IN ('deploying','verifying') AND started_at IS NOT NULL "
            "AND next_observation_at >= started_at)",
            name="external_observation_schedule",
        ),
        CheckConstraint(
            "claim_expires_at IS NULL OR claim_expires_at > created_at",
            name="claim_timeline",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code ~ '^[a-z][a-z0-9_]{0,79}$'",
            name="failure_code",
        ),
        CheckConstraint(
            "(started_at IS NULL AND provider_reference IS NULL) OR "
            "(started_at IS NOT NULL AND provider_reference IS NOT NULL AND attempts >= 1)",
            name="provider_execution",
        ),
        CheckConstraint(
            "(started_at IS NULL OR started_at >= created_at) AND "
            "(endpoint_observed_at IS NULL OR endpoint_observed_at >= started_at) AND "
            "(ready_at IS NULL OR ready_at >= endpoint_observed_at) AND "
            "(completed_at IS NULL OR completed_at >= created_at) AND "
            "(deletion_requested_at IS NULL OR deletion_requested_at >= created_at) AND "
            "(deleted_at IS NULL OR deleted_at >= deletion_requested_at)",
            name="lifecycle_timeline",
        ),
        CheckConstraint(
            "(status = 'requested' AND started_at IS NULL AND provider_reference IS NULL "
            "AND endpoint_observed_at IS NULL AND ready_at IS NULL AND completed_at IS NULL "
            "AND deletion_requested_at IS NULL AND deleted_at IS NULL AND endpoint_url IS NULL "
            "AND routing_reference IS NULL AND failure_code IS NULL) OR "
            "(status = 'deploying' AND started_at IS NOT NULL AND endpoint_observed_at IS NULL "
            "AND ready_at IS NULL AND completed_at IS NULL AND deletion_requested_at IS NULL "
            "AND deleted_at IS NULL AND endpoint_url IS NULL AND routing_reference IS NULL "
            "AND failure_code IS NULL) OR "
            "(status = 'verifying' AND started_at IS NOT NULL AND endpoint_observed_at IS NOT NULL "
            "AND ready_at IS NULL AND completed_at IS NULL AND deletion_requested_at IS NULL "
            "AND deleted_at IS NULL AND endpoint_url IS NOT NULL AND routing_reference IS NOT NULL "
            "AND failure_code IS NULL) OR "
            "(status = 'ready' AND started_at IS NOT NULL AND endpoint_observed_at IS NOT NULL "
            "AND ready_at IS NOT NULL AND completed_at IS NULL AND deletion_requested_at IS NULL "
            "AND deleted_at IS NULL AND endpoint_url IS NOT NULL AND routing_reference IS NOT NULL "
            "AND failure_code IS NULL) OR "
            "(status = 'failed' AND completed_at IS NOT NULL AND endpoint_observed_at IS NULL "
            "AND ready_at IS NULL AND deletion_requested_at IS NULL AND deleted_at IS NULL "
            "AND endpoint_url IS NULL AND routing_reference IS NULL "
            "AND failure_code IS NOT NULL) OR "
            "(status = 'cancelled' AND completed_at IS NOT NULL "
            "AND endpoint_observed_at IS NULL AND ready_at IS NULL "
            "AND deletion_requested_at IS NULL AND deleted_at IS NULL "
            "AND endpoint_url IS NULL AND routing_reference IS NULL AND failure_code IS NULL) OR "
            "(status = 'deleting' AND deletion_requested_at IS NOT NULL "
            "AND endpoint_observed_at IS NULL AND ready_at IS NULL AND completed_at IS NULL "
            "AND deleted_at IS NULL AND endpoint_url IS NULL AND routing_reference IS NULL "
            "AND failure_code IS NULL) OR "
            "(status = 'deleted' AND deletion_requested_at IS NOT NULL AND deleted_at IS NOT NULL "
            "AND deleted_at >= deletion_requested_at AND endpoint_observed_at IS NULL "
            "AND ready_at IS NULL AND completed_at IS NULL AND endpoint_url IS NULL "
            "AND routing_reference IS NULL AND failure_code IS NULL)",
            name="lifecycle_state",
        ),
        ForeignKeyConstraint(
            ["project_id", "environment_id"],
            ["environment_instances.project_id", "environment_instances.id"],
            ondelete="RESTRICT",
            name="fk_deployment_environment",
        ),
        ForeignKeyConstraint(
            ["project_id", "project_environment_id"],
            ["project_environments.project_id", "project_environments.id"],
            ondelete="RESTRICT",
            name="fk_deployment_project_environment",
        ),
        ForeignKeyConstraint(
            ["project_id", "repository_id", "build_id"],
            ["builds.project_id", "builds.repository_id", "builds.id"],
            ondelete="RESTRICT",
            name="fk_deployment_build",
        ),
        UniqueConstraint("project_id", "environment_id", "id", name="uq_deployment_environment"),
        UniqueConstraint(
            "project_id", "project_environment_id", "id", name="uq_deployment_project_environment"
        ),
        Index("ix_deployments_project_created", "project_id", "created_at"),
        Index(
            "uq_deployments_request_key",
            "project_id",
            "requester_id",
            "request_kind",
            "request_key",
            unique=True,
            postgresql_where=text("request_key IS NOT NULL"),
        ),
        Index("ix_deployments_environment_status", "environment_id", "status"),
        Index("ix_deployments_target_status", "target_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    requester_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    request_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    request_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"))
    environment_id: Mapped[UUID | None] = mapped_column(nullable=True)
    project_environment_id: Mapped[UUID | None] = mapped_column(nullable=True)
    repository_id: Mapped[UUID] = mapped_column(ForeignKey("connected_repositories.id"))
    build_id: Mapped[UUID] = mapped_column(ForeignKey("builds.id"))
    target_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    artifact: Mapped[dict[str, object]] = mapped_column(JSONB)
    specification: Mapped[dict[str, object]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20))
    generation: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    endpoint_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deletion_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_reference: Mapped[str | None] = mapped_column(String(255))
    claim_token: Mapped[UUID | None] = mapped_column()
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    endpoint_url: Mapped[str | None] = mapped_column(String(2048))
    routing_reference: Mapped[str | None] = mapped_column(String(200))
    failure_code: Mapped[str | None] = mapped_column(String(80))
    execution_strategy: Mapped[str] = mapped_column(String(32), default="hub_managed")
    external_workflow_run_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    next_observation_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeploymentExecutionLogRow(Base):
    __tablename__ = "deployment_execution_logs"
    __table_args__ = (
        CheckConstraint("generation >= 1", name="positive_generation"),
        CheckConstraint("octet_length(content) <= 65536", name="bounded_content"),
    )

    deployment_id: Mapped[UUID] = mapped_column(
        ForeignKey("deployments.id", ondelete="CASCADE"), primary_key=True
    )
    generation: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)


class EnvironmentInstanceDeploymentRow(Base):
    __tablename__ = "environment_instance_deployments"
    __table_args__ = (
        CheckConstraint("NOT (ready AND cleanup_pending)", name="lifecycle_facts"),
        ForeignKeyConstraint(
            ["project_id", "environment_id"],
            ["environment_instances.project_id", "environment_instances.id"],
            ondelete="CASCADE",
            name="fk_environment_deployment_instance",
        ),
        ForeignKeyConstraint(
            ["project_id", "environment_id", "deployment_id"],
            ["deployments.project_id", "deployments.environment_id", "deployments.id"],
            ondelete="RESTRICT",
            name="fk_environment_deployment_deployment",
        ),
        Index("ix_environment_instance_deployments_project", "project_id", "environment_id"),
    )

    project_id: Mapped[UUID] = mapped_column(primary_key=True)
    environment_id: Mapped[UUID] = mapped_column(primary_key=True)
    deployment_id: Mapped[UUID] = mapped_column(primary_key=True)
    ready: Mapped[bool] = mapped_column(default=False)
    cleanup_pending: Mapped[bool] = mapped_column(default=False)
