"""Persistence records for projects, memberships, and environments."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base, utc_now


class ProjectRow(Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_project_organization_name"),
        UniqueConstraint("organization_id", "id", name="uq_project_organization_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ProjectMembershipRow(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        CheckConstraint("role IN ('developer', 'admin')", name="role"),
        UniqueConstraint("project_id", "user_id", name="uq_memberships_project_user"),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            ondelete="CASCADE",
            name="fk_membership_project_organization",
        ),
        ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            ondelete="CASCADE",
            name="fk_membership_organization_member",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    role: Mapped[str] = mapped_column(String(20), default="developer")


class ProjectEnvironmentRow(Base):
    __tablename__ = "project_environments"
    __table_args__ = (
        CheckConstraint(
            "(lifetime = 'ephemeral' AND maximum_lifetime_seconds BETWEEN 1 AND 2592000) OR "
            "(lifetime = 'persistent' AND maximum_lifetime_seconds IS NULL)",
            name="lifetime_policy",
        ),
        UniqueConstraint("project_id", "name", name="uq_project_environment"),
        UniqueConstraint("project_id", "id", name="uq_project_environment_project_id"),
        UniqueConstraint("organization_id", "id", name="uq_project_environment_org_id"),
        CheckConstraint(
            "(customer_server_id IS NULL AND domain IS NULL) OR "
            "(customer_server_id IS NOT NULL AND domain IS NOT NULL AND lifetime = 'persistent')",
            name="hosting_assignment",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_environment_organization",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "customer_server_id"],
            ["customer_vps.organization_id", "customer_vps.id"],
            name="fk_project_environment_customer_server_organization",
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    lifetime: Mapped[str] = mapped_column(
        String(20), default="ephemeral", server_default="ephemeral"
    )
    maximum_lifetime_seconds: Mapped[int | None] = mapped_column(Integer, default=86400)
    customer_server_id: Mapped[UUID | None] = mapped_column(nullable=True)
    domain: Mapped[str | None] = mapped_column(String(253), nullable=True)
