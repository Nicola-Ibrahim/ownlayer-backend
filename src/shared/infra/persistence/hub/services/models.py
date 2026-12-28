"""Project-owned deployable service configuration."""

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
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base, utc_now


class ServiceRow(Base):
    __tablename__ = "services"
    __table_args__ = (
        CheckConstraint("configuration_revision >= 1", name="configuration_revision"),
        UniqueConstraint("project_id", "service_name", name="uq_service_project_name"),
        UniqueConstraint("project_id", "id", name="uq_service_project_id"),
        UniqueConstraint(
            "project_id", "id", "repository_id", name="uq_service_project_repository_identity"
        ),
        Index("ix_services_project_updated", "project_id", "updated_at"),
        ForeignKeyConstraint(
            ["project_id", "repository_id"],
            ["connected_repositories.project_id", "connected_repositories.id"],
            ondelete="RESTRICT",
            name="fk_service_source_repository_project",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    repository_id: Mapped[UUID] = mapped_column()
    service_name: Mapped[str] = mapped_column(String(63))
    configuration_revision: Mapped[int] = mapped_column(Integer)
    specification: Mapped[dict[str, object]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ActiveServiceReleaseRow(Base):
    """The last verified deployment serving a service environment."""

    __tablename__ = "active_service_releases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "service_id"],
            ["services.project_id", "services.id"],
            ondelete="CASCADE",
            name="fk_active_release_service",
        ),
        ForeignKeyConstraint(
            ["project_id", "environment_id"],
            ["project_environments.project_id", "project_environments.id"],
            ondelete="CASCADE",
            name="fk_active_release_environment",
        ),
        ForeignKeyConstraint(
            ["project_id", "environment_id", "deployment_id"],
            [
                "deployments.project_id",
                "deployments.project_environment_id",
                "deployments.id",
            ],
            ondelete="RESTRICT",
            name="fk_active_release_deployment",
        ),
    )

    project_id: Mapped[UUID] = mapped_column(primary_key=True)
    service_id: Mapped[UUID] = mapped_column(primary_key=True)
    environment_id: Mapped[UUID] = mapped_column(primary_key=True)
    deployment_id: Mapped[UUID] = mapped_column(nullable=False)
    activated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
