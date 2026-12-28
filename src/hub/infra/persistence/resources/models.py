"""Persistence records; schema preserved from foundation."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base, utc_now


class ResourceRow(Base):
    __tablename__ = "resources"
    __table_args__ = (
        CheckConstraint("desired_state IN ('running', 'deleted')", name="desired_state"),
        CheckConstraint(
            "status IN ('pending','provisioning','ready','failed','deleting',"
            "'cleanup_failed','deleted')",
            name="status",
        ),
        CheckConstraint("revision >= 1 AND generation >= 1", name="positive_revisions"),
        CheckConstraint("expires_at > created_at", name="positive_lease"),
        CheckConstraint(
            "(status = 'deleted' AND deleted_at IS NOT NULL) OR "
            "(status != 'deleted' AND deleted_at IS NULL)",
            name="deleted_at_lifecycle",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code ~ '^[a-z][a-z0-9_]{0,79}$'",
            name="failure_code",
        ),
        CheckConstraint(
            "status NOT IN ('failed','cleanup_failed') OR failure_code IS NOT NULL",
            name="failure_state_reason",
        ),
        CheckConstraint(
            "status != 'deleted' OR failure_code IS NULL",
            name="deleted_failure_code",
        ),
        CheckConstraint(
            "deletion_reason IS NULL OR deletion_reason IN "
            "('requested','expired','cancelled','pr_closed','provision_failed')",
            name="deletion_reason",
        ),
        Index("ix_resources_project_status", "project_id", "status"),
        Index("ix_resources_expiry", "desired_state", "expires_at"),
        UniqueConstraint("project_id", "id", name="uq_resource_project_id"),
        ForeignKeyConstraint(
            ["project_id", "environment_id"],
            ["project_environments.project_id", "project_environments.id"],
            name="fk_resource_project_environment",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    environment_id: Mapped[UUID | None] = mapped_column(ForeignKey("project_environments.id"))
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    display_name: Mapped[str] = mapped_column(String(100))
    template_id: Mapped[str] = mapped_column(String(100))
    target_id: Mapped[str] = mapped_column(String(100))
    size_id: Mapped[str] = mapped_column(String(50))
    configuration: Mapped[dict[str, Any]] = mapped_column(JSONB)
    work_reference: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    desired_state: Mapped[str] = mapped_column(String(20), default="running")
    status: Mapped[str] = mapped_column(String(30), default="pending")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    generation: Mapped[int] = mapped_column(Integer, default=1)
    installation_id: Mapped[UUID]
    provider_id: Mapped[str | None] = mapped_column(String(255))
    endpoint: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    failure_code: Mapped[str | None] = mapped_column(String(80))
    deletion_reason: Mapped[str | None] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ResourceOperationRow(Base):
    __tablename__ = "operations"
    __table_args__ = (
        CheckConstraint("action IN ('provision','delete','reconcile')", name="action"),
        CheckConstraint(
            "status IN ('pending','running','succeeded','failed','cancelled')", name="status"
        ),
        CheckConstraint("attempts >= 0 AND resource_generation >= 1", name="attempt_generation"),
        UniqueConstraint(
            "resource_id", "resource_generation", "action", name="uq_operation_intent"
        ),
        UniqueConstraint("resource_id", "id", name="uq_operation_resource_id"),
        Index("ix_operations_due", "status", "next_attempt_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    resource_id: Mapped[UUID] = mapped_column(ForeignKey("resources.id"))
    resource_generation: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None]
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_outcome_uncertain: Mapped[bool] = mapped_column(Boolean, default=False)
    error_code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IdempotencyRecordRow(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint("user_id", "project_id", "route", "key", name="uq_idempotency_scope"),
        ForeignKeyConstraint(
            ["project_id", "resource_id"],
            ["resources.project_id", "resources.id"],
            name="fk_idempotency_project_resource",
        ),
        ForeignKeyConstraint(
            ["resource_id", "operation_id"],
            ["operations.resource_id", "operations.id"],
            name="fk_idempotency_resource_operation",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    route: Mapped[str] = mapped_column(String(100))
    key: Mapped[str] = mapped_column(String(128))
    resource_id: Mapped[UUID] = mapped_column(ForeignKey("resources.id"))
    operation_id: Mapped[UUID] = mapped_column(ForeignKey("operations.id"))
    requested_ttl_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class QuotaBudgetRow(Base):
    """One row per project or target; later workflows lock rows in a fixed order."""

    __tablename__ = "quota_budgets"
    __table_args__ = (
        CheckConstraint("scope IN ('project','target')", name="scope"),
        CheckConstraint(
            "max_resources >= 0 AND max_cpu_millis >= 0 AND max_memory_bytes >= 0 "
            "AND max_storage_bytes >= 0",
            name="nonnegative",
        ),
    )

    scope: Mapped[str] = mapped_column(String(20), primary_key=True)
    scope_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    max_resources: Mapped[int] = mapped_column(Integer)
    max_cpu_millis: Mapped[int] = mapped_column(Integer)
    max_memory_bytes: Mapped[int] = mapped_column(BigInteger)
    max_storage_bytes: Mapped[int] = mapped_column(BigInteger)


class ReservationRow(Base):
    __tablename__ = "reservations"
    __table_args__ = (
        CheckConstraint(
            "cpu_millis >= 0 AND memory_bytes >= 0 AND storage_bytes >= 0", name="nonnegative"
        ),
    )

    resource_id: Mapped[UUID] = mapped_column(ForeignKey("resources.id"), primary_key=True)
    cpu_millis: Mapped[int] = mapped_column(Integer)
    memory_bytes: Mapped[int] = mapped_column(BigInteger)
    storage_bytes: Mapped[int] = mapped_column(BigInteger)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ResourceSecretRow(Base):
    __tablename__ = "resource_secrets"

    resource_id: Mapped[UUID] = mapped_column(ForeignKey("resources.id"), primary_key=True)
    key_id: Mapped[str] = mapped_column(String(100))
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ProviderOrphanRow(Base):
    __tablename__ = "provider_orphans"
    resource_id: Mapped[UUID] = mapped_column(primary_key=True)
    installation_id: Mapped[UUID]
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
