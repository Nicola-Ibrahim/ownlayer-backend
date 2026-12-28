"""Durable state for accepted repository creation and source import requests."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base, utc_now


class PrivateRepositoryCreationRow(Base):
    __tablename__ = "private_repository_creations"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'succeeded', 'failed')", name="status_value"),
        CheckConstraint(
            "(status = 'succeeded' AND provider_repository_id IS NOT NULL AND slug IS NOT NULL "
            "AND web_url IS NOT NULL AND default_branch IS NOT NULL AND error_code IS NULL) OR "
            "(status = 'pending' AND provider_repository_id IS NULL AND slug IS NULL "
            "AND web_url IS NULL AND default_branch IS NULL AND error_code IS NULL) OR "
            "(status = 'failed' AND provider_repository_id IS NULL AND slug IS NULL "
            "AND web_url IS NULL AND default_branch IS NULL AND error_code IS NOT NULL)",
            name="result_state",
        ),
        ForeignKeyConstraint(
            ["project_id", "connector_id"],
            ["platform_connectors.project_id", "platform_connectors.id"],
            ondelete="CASCADE",
            name="fk_private_repository_creation_connector_project",
        ),
        Index(
            "uq_private_repository_creation_pending_name",
            "project_id",
            "connector_id",
            "name",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    connector_id: Mapped[UUID] = mapped_column()
    requested_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    installation_id: Mapped[int] = mapped_column(BigInteger)
    account_login: Mapped[str] = mapped_column(String(255))
    github_user_id: Mapped[int] = mapped_column(BigInteger)
    github_user_login: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(String(350), nullable=True)
    status: Mapped[str] = mapped_column(String(20))
    provider_repository_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    slug: Mapped[str | None] = mapped_column(String(200), nullable=True)
    web_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    default_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class SourceImportRow(Base):
    __tablename__ = "source_imports"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'succeeded', 'failed')", name="status_value"),
        CheckConstraint("archive_size_bytes BETWEEN 1 AND 50000000", name="archive_size"),
        CheckConstraint(
            "(status = 'succeeded' AND repository_id IS NOT NULL "
            "AND provider_repository_id IS NOT NULL AND slug IS NOT NULL AND web_url IS NOT NULL "
            "AND default_branch IS NOT NULL AND error_code IS NULL) OR "
            "(status = 'pending' AND repository_id IS NULL AND provider_repository_id IS NULL "
            "AND slug IS NULL AND web_url IS NULL AND default_branch IS NULL "
            "AND error_code IS NULL) OR "
            "(status = 'failed' AND repository_id IS NULL AND provider_repository_id IS NULL "
            "AND slug IS NULL AND web_url IS NULL AND default_branch IS NULL "
            "AND error_code IS NOT NULL)",
            name="result_state",
        ),
        ForeignKeyConstraint(
            ["project_id", "connector_id"],
            ["platform_connectors.project_id", "platform_connectors.id"],
            ondelete="CASCADE",
            name="fk_source_import_connector_project",
        ),
        UniqueConstraint("project_id", "id", name="uq_source_import_project_id"),
        Index("ix_source_imports_project_created", "project_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    connector_id: Mapped[UUID] = mapped_column()
    requested_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    installation_id: Mapped[int] = mapped_column(BigInteger)
    account_login: Mapped[str] = mapped_column(String(255))
    github_user_id: Mapped[int] = mapped_column(BigInteger)
    github_user_login: Mapped[str] = mapped_column(String(255))
    archive_sha256: Mapped[str] = mapped_column(String(64))
    archive_size_bytes: Mapped[int] = mapped_column()
    repository_name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(String(200), nullable=True)
    exclude_paths: Mapped[list[str]] = mapped_column(JSONB)
    approved_warning_paths: Mapped[list[str]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20))
    repository_id: Mapped[UUID | None] = mapped_column(nullable=True)
    provider_repository_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    slug: Mapped[str | None] = mapped_column(String(200), nullable=True)
    web_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    default_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SourceImportArchiveRow(Base):
    __tablename__ = "source_import_archives"

    import_id: Mapped[UUID] = mapped_column(
        ForeignKey("source_imports.id", ondelete="CASCADE"), primary_key=True
    )
    content: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
