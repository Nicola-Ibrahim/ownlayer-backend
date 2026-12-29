"""Persist isolated environment instances and their aggregate-owned observations."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base


class EnvironmentInstanceRow(Base):
    __tablename__ = "environment_instances"
    __table_args__ = (
        CheckConstraint(
            "status IN ('requested','building','preparing','ready','failed','deleting','deleted')",
            name="status",
        ),
        CheckConstraint("generation >= 1 AND version >= 0", name="generation_version"),
        CheckConstraint("build_id IS NOT NULL OR build_ready = false", name="build_readiness"),
        CheckConstraint(
            "build_id IS NULL OR source_repository_id IS NOT NULL",
            name="build_repository",
        ),
        CheckConstraint(
            "pull_request_number IS NULL OR "
            "(pull_request_number > 0 AND build_id IS NOT NULL "
            "AND source_repository_id IS NOT NULL)",
            name="pull_request_identity",
        ),
        CheckConstraint(
            "database_version IS NULL OR database_version ~ '^[0-9]{1,3}(\\.[0-9]{1,3})?$'",
            name="database_version",
        ),
        CheckConstraint("expires_at > created_at", name="lifetime"),
        CheckConstraint(
            "(source_repository_id IS NULL AND source_commit_sha IS NULL) OR "
            "(source_repository_id IS NOT NULL AND source_commit_sha ~ "
            "'^([0-9a-f]{40}|[0-9a-f]{64})$')",
            name="source_revision",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code ~ '^[a-z][a-z0-9_]{0,79}$'",
            name="failure_code",
        ),
        CheckConstraint(
            "(status = 'failed' AND completed_at IS NOT NULL AND failure_code IS NOT NULL) OR "
            "(status <> 'failed' AND failure_code IS NULL)",
            name="failure_state",
        ),
        CheckConstraint(
            "(status IN ('requested','building','preparing','ready') AND completed_at IS NULL "
            "AND cleanup_requested_at IS NULL) OR "
            "(status = 'failed' AND cleanup_requested_at IS NULL "
            "AND completed_at >= created_at) OR "
            "(status = 'deleting' AND cleanup_requested_at IS NOT NULL "
            "AND completed_at IS NULL) OR "
            "(status = 'deleted' AND cleanup_requested_at IS NOT NULL "
            "AND completed_at >= cleanup_requested_at)",
            name="lifecycle_timestamps",
        ),
        ForeignKeyConstraint(
            ["project_id", "definition_id"],
            ["project_environments.project_id", "project_environments.id"],
            ondelete="RESTRICT",
            name="fk_environment_instance_definition",
        ),
        ForeignKeyConstraint(
            ["project_id", "source_repository_id"],
            ["connected_repositories.project_id", "connected_repositories.id"],
            ondelete="RESTRICT",
            name="fk_environment_instance_repository",
        ),
        ForeignKeyConstraint(
            ["project_id", "source_repository_id", "build_id"],
            ["builds.project_id", "builds.repository_id", "builds.id"],
            ondelete="RESTRICT",
            name="fk_environment_instance_build",
        ),
        UniqueConstraint("project_id", "id", name="uq_environment_instance_project_id"),
        UniqueConstraint("build_id", name="uq_environment_instance_build_id"),
        Index("ix_environment_instances_expiry", "status", "expires_at"),
        Index("ix_environment_instances_project_created", "project_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"))
    definition_id: Mapped[UUID] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    source_repository_id: Mapped[UUID | None] = mapped_column()
    source_commit_sha: Mapped[str | None] = mapped_column(String(64))
    build_id: Mapped[UUID | None] = mapped_column()
    build_ready: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    pull_request_number: Mapped[int | None] = mapped_column(Integer)
    database_version: Mapped[str | None] = mapped_column(String(10))
    deployment_specification: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20))
    generation: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cleanup_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(80))


class EnvironmentInstanceResourceRow(Base):
    __tablename__ = "environment_instance_resources"
    __table_args__ = (
        CheckConstraint("NOT (ready AND cleanup_pending)", name="lifecycle_facts"),
        ForeignKeyConstraint(
            ["project_id", "environment_id"],
            ["environment_instances.project_id", "environment_instances.id"],
            ondelete="CASCADE",
            name="fk_environment_resource_instance",
        ),
        ForeignKeyConstraint(
            ["project_id", "resource_id"],
            ["resources.project_id", "resources.id"],
            ondelete="RESTRICT",
            name="fk_environment_resource_resource",
        ),
        Index("ix_environment_instance_resources_project", "project_id", "environment_id"),
    )

    project_id: Mapped[UUID] = mapped_column(primary_key=True)
    environment_id: Mapped[UUID] = mapped_column(primary_key=True)
    resource_id: Mapped[UUID] = mapped_column(primary_key=True)
    ready: Mapped[bool] = mapped_column(Boolean, default=False)
    cleanup_pending: Mapped[bool] = mapped_column(Boolean, default=False)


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
