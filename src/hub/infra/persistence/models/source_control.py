"""Persistence records for project provider connections and repository roles."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base, utc_now


class SourceControlConnectionRow(Base):
    __tablename__ = "platform_connectors"
    __table_args__ = (
        CheckConstraint("provider = 'github'", name="provider"),
        CheckConstraint(
            "(connected AND installation_id > 0 AND account_id > 0) OR "
            "(NOT connected AND installation_id IS NULL)",
            name="installation_identity",
        ),
        CheckConstraint(
            "(github_user_id IS NULL AND github_user_login IS NULL) OR "
            "(github_user_id > 0 AND length(trim(github_user_login)) > 0)",
            name="github_user_identity",
        ),
        UniqueConstraint(
            "project_id", "provider", "account_id", name="uq_project_connector_account_id"
        ),
        UniqueConstraint(
            "project_id", "provider", "installation_id", name="uq_project_connector_installation"
        ),
        UniqueConstraint("project_id", "id", name="uq_connector_project_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(20))
    account_login: Mapped[str] = mapped_column(String(255))
    installation_id: Mapped[int | None] = mapped_column(nullable=True)
    account_id: Mapped[int | None] = mapped_column(nullable=True)
    github_user_id: Mapped[int | None] = mapped_column(nullable=True)
    github_user_login: Mapped[str | None] = mapped_column(String(255), nullable=True)
    connected_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    connected: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class GitHubConnectionAttemptRow(Base):
    __tablename__ = "github_connection_attempts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('install', 'authorize', 'verifying_installation', "
            "'verifying_user', 'rejected')",
            name="status",
        ),
    )

    state_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    pkce_challenge: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(20))
    installation_id: Mapped[int | None] = mapped_column(nullable=True)
    account_id: Mapped[int | None] = mapped_column(nullable=True)
    account_login: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RepositoryRow(Base):
    __tablename__ = "connected_repositories"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "provider",
            "provider_repository_id",
            name="uq_project_provider_repository",
        ),
        UniqueConstraint("project_id", "id", name="uq_repository_project_id"),
        ForeignKeyConstraint(
            ["project_id", "connector_id"],
            ["platform_connectors.project_id", "platform_connectors.id"],
            ondelete="CASCADE",
            name="fk_repository_connector_project",
        ),
        CheckConstraint("provider = 'github'", name="provider"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    connector_id: Mapped[UUID] = mapped_column()
    provider: Mapped[str] = mapped_column(String(20))
    provider_repository_id: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(200))
    web_url: Mapped[str] = mapped_column(String(500))
    default_branch: Mapped[str] = mapped_column(String(255))
    connected: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class RepositoryAccessRow(Base):
    __tablename__ = "repository_accesses"
    __table_args__ = (
        CheckConstraint("role IN ('editor', 'viewer')", name="role"),
        ForeignKeyConstraint(
            ["project_id", "repository_id"],
            ["connected_repositories.project_id", "connected_repositories.id"],
            ondelete="CASCADE",
            name="fk_repository_access_repository_project",
        ),
        ForeignKeyConstraint(
            ["project_id", "user_id"],
            ["memberships.project_id", "memberships.user_id"],
            ondelete="CASCADE",
            name="fk_repository_access_membership_project",
        ),
    )

    project_id: Mapped[UUID] = mapped_column()

    repository_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(20))


class WorkflowActionRequestRow(Base):
    __tablename__ = "workflow_action_requests"
    __table_args__ = (
        CheckConstraint("action IN ('trigger', 'retry', 'cancel')", name="action"),
        CheckConstraint("state IN ('pending', 'completed', 'rejected', 'uncertain')", name="state"),
        CheckConstraint("run_id IS NULL OR run_id ~ '^[0-9]{1,20}$'", name="run_id"),
        CheckConstraint(
            "(state = 'pending' AND run_id IS NULL AND completed_at IS NULL "
            "AND failure_code IS NULL AND failure_kind IS NULL) OR "
            "(state = 'uncertain' AND run_id IS NULL AND completed_at IS NOT NULL "
            "AND failure_code IS NULL AND failure_kind IS NULL) OR "
            "(state = 'completed' AND completed_at IS NOT NULL AND failure_code IS NULL "
            "AND failure_kind IS NULL) OR "
            "(state = 'rejected' AND run_id IS NULL AND completed_at IS NOT NULL "
            "AND failure_code IS NOT NULL AND failure_kind IS NOT NULL)",
            name="lifecycle",
        ),
        CheckConstraint(
            "failure_kind IS NULL OR failure_kind IN "
            "('not_found', 'conflict', 'invalid', 'forbidden')",
            name="failure_kind",
        ),
        ForeignKeyConstraint(
            ["project_id", "repository_id"],
            ["connected_repositories.project_id", "connected_repositories.id"],
            ondelete="CASCADE",
            name="fk_workflow_action_request_repository_project",
        ),
        UniqueConstraint(
            "project_id",
            "repository_id",
            "actor_id",
            "action",
            "idempotency_key",
            name="uq_workflow_action_request_key",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column()
    repository_id: Mapped[UUID] = mapped_column()
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    action: Mapped[str] = mapped_column(String(20))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    fingerprint: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    run_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    failure_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
