"""Organization-owned server targets and protected connection credentials."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.db.base import Base, utc_now


class CustomerVpsRow(Base):
    __tablename__ = "customer_vps"
    __table_args__ = (
        CheckConstraint("port BETWEEN 1 AND 65535", name="port_range"),
        CheckConstraint("version >= 0", name="version_nonnegative"),
        CheckConstraint(
            "(status = 'verified' AND verified_at IS NOT NULL AND inspection IS NOT NULL) OR "
            "(status IN ('pending_verification', 'disconnected') AND inspection IS NULL)",
            name="lifecycle_state",
        ),
        CheckConstraint(
            "(status = 'disconnected' AND credential_ciphertext IS NULL "
            "AND credential_key_id IS NULL AND deployment_credential_ciphertext IS NULL "
            "AND deployment_credential_key_id IS NULL) OR "
            "(status <> 'disconnected' AND credential_ciphertext IS NOT NULL "
            "AND credential_key_id IS NOT NULL)",
            name="credential_lifecycle",
        ),
        CheckConstraint(
            "(deployment_credential_ciphertext IS NULL AND "
            "deployment_credential_key_id IS NULL) OR "
            "(deployment_credential_ciphertext IS NOT NULL AND "
            "deployment_credential_key_id IS NOT NULL)",
            name="deployment_credential_pair",
        ),
        UniqueConstraint("organization_id", "name", name="uq_customer_vps_name"),
        UniqueConstraint("organization_id", "id", name="uq_customer_vps_org_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    hostname: Mapped[str] = mapped_column(String(253))
    port: Mapped[int] = mapped_column(Integer)
    username: Mapped[str] = mapped_column(String(32))
    host_key_fingerprint: Mapped[str] = mapped_column(String(52))
    status: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    inspection: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    credential_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    credential_key_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    deployment_credential_ciphertext: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    deployment_credential_key_id: Mapped[str | None] = mapped_column(String(100), nullable=True)


class ServerVerificationOperationRow(Base):
    __tablename__ = "customer_vps_verifications"
    __table_args__ = (
        CheckConstraint("attempts BETWEEN 0 AND 3", name="attempts_range"),
        CheckConstraint("dispatch_generation >= 0", name="dispatch_generation_nonnegative"),
        CheckConstraint("execution_protocol IN ('v1', 'v2')", name="execution_protocol_valid"),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
            name="status_valid",
        ),
        CheckConstraint("expected_server_version >= 0", name="server_version_nonnegative"),
        CheckConstraint(
            "(claim_token IS NULL AND claim_expires_at IS NULL) OR "
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL)",
            name="claim_state",
        ),
        CheckConstraint(
            "(status IN ('succeeded', 'failed', 'cancelled') AND completed_at IS NOT NULL) OR "
            "(status IN ('pending', 'running') AND completed_at IS NULL)",
            name="completion_state",
        ),
        ForeignKeyConstraint(
            ["organization_id", "server_id"],
            ["customer_vps.organization_id", "customer_vps.id"],
            name="fk_customer_vps_verification_server",
            ondelete="CASCADE",
        ),
        Index(
            "ix_customer_vps_verifications_due",
            "next_attempt_at",
            "created_at",
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
        Index(
            "uq_customer_vps_verification_active",
            "organization_id",
            "server_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column()
    server_id: Mapped[UUID] = mapped_column()
    expected_server_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))
    attempts: Mapped[int] = mapped_column(Integer)
    dispatch_generation: Mapped[int] = mapped_column(Integer, default=0)
    execution_protocol: Mapped[str] = mapped_column(String(12), nullable=False, default="v1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None] = mapped_column(nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)


class ServerConfigurationOperationRow(Base):
    __tablename__ = "customer_vps_configurations"
    __table_args__ = (
        CheckConstraint("attempts BETWEEN 0 AND 3", name="attempts_range"),
        CheckConstraint("dispatch_generation >= 0", name="dispatch_generation_nonnegative"),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
            name="status_valid",
        ),
        CheckConstraint("expected_server_version >= 0", name="server_version_nonnegative"),
        CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        CheckConstraint(
            "(status IN ('succeeded', 'failed', 'cancelled') AND completed_at IS NOT NULL) OR "
            "(status IN ('pending', 'running') AND completed_at IS NULL)",
            name="completion_state",
        ),
        ForeignKeyConstraint(
            ["organization_id", "server_id"],
            ["customer_vps.organization_id", "customer_vps.id"],
            name="fk_customer_vps_configuration_server",
            ondelete="CASCADE",
        ),
        Index(
            "ix_customer_vps_configurations_due",
            "next_attempt_at",
            "created_at",
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
        Index(
            "uq_customer_vps_configuration_active",
            "organization_id",
            "server_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column()
    server_id: Mapped[UUID] = mapped_column()
    expected_server_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))
    attempts: Mapped[int] = mapped_column(Integer)
    dispatch_generation: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None] = mapped_column(nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    deployment_public_key: Mapped[str | None] = mapped_column(String(512), nullable=True)


class AwsCustomerConnectionRow(Base):
    __tablename__ = "customer_aws_connections"
    __table_args__ = (
        CheckConstraint(
            "status IN ('unverified', 'verified', 'disconnected')", name="status_valid"
        ),
        CheckConstraint("version >= 0", name="version_nonnegative"),
        CheckConstraint(
            "(status = 'verified' AND verified_at IS NOT NULL "
            "AND verified_account_id IS NOT NULL) OR "
            "(status IN ('unverified', 'disconnected') AND verified_at IS NULL "
            "AND verified_account_id IS NULL)",
            name="verification_state",
        ),
        UniqueConstraint("organization_id", "id", name="uq_customer_aws_connection_org_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), index=True
    )
    role_arn: Mapped[str] = mapped_column(String(640))
    external_id: Mapped[str] = mapped_column(String(128))
    region: Mapped[str] = mapped_column(String(40))
    state_bucket: Mapped[str] = mapped_column(String(63))
    state_key_prefix: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20))
    version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_account_id: Mapped[str | None] = mapped_column(String(12), nullable=True)


class TerraformStackRow(Base):
    __tablename__ = "terraform_stacks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ready', 'applying', 'failed', 'disconnected')", name="status_valid"
        ),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "blueprint = 'aws-fastapi-vps-postgresql' AND blueprint_version = '1.0.0'",
            name="blueprint_supported",
        ),
        CheckConstraint(
            "(status = 'applying' AND active_run_id IS NOT NULL) OR "
            "(status <> 'applying' AND active_run_id IS NULL)",
            name="active_run_state",
        ),
        ForeignKeyConstraint(
            ["organization_id", "connection_id"],
            ["customer_aws_connections.organization_id", "customer_aws_connections.id"],
            name="fk_terraform_stack_customer_connection",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "active_run_id"],
            ["terraform_runs.organization_id", "terraform_runs.id"],
            name="fk_terraform_stack_active_run",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        UniqueConstraint("organization_id", "name", name="uq_terraform_stack_name"),
        UniqueConstraint("organization_id", "id", name="uq_terraform_stack_org_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(index=True)
    connection_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String(40))
    blueprint: Mapped[str] = mapped_column(String(100))
    blueprint_version: Mapped[str] = mapped_column(String(20))
    configuration: Mapped[dict[str, object]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20))
    revision: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    active_run_id: Mapped[UUID | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class TerraformRunRow(Base):
    __tablename__ = "terraform_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'planned', 'approved', 'applying', "
            "'succeeded', 'failed', 'stale')",
            name="status_valid",
        ),
        CheckConstraint("stack_revision >= 1", name="stack_revision_positive"),
        CheckConstraint("attempts BETWEEN 0 AND 5", name="attempts_range"),
        CheckConstraint("dispatch_generation >= 0", name="dispatch_generation_nonnegative"),
        CheckConstraint(
            "(status IN ('running', 'applying') AND claim_token IS NOT NULL "
            "AND claim_expires_at IS NOT NULL) OR "
            "(status NOT IN ('running', 'applying') AND claim_token IS NULL "
            "AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        CheckConstraint(
            "(status IN ('succeeded', 'failed', 'stale') "
            "AND completed_at IS NOT NULL) OR "
            "(status NOT IN ('succeeded', 'failed', 'stale') "
            "AND completed_at IS NULL)",
            name="completion_state",
        ),
        CheckConstraint(
            "(plan_digest IS NULL AND plan_storage_key IS NULL) OR "
            "(plan_digest ~ '^[a-f0-9]{64}$' AND plan_storage_key IS NOT NULL)",
            name="plan_artifact_state",
        ),
        CheckConstraint(
            "(status NOT IN ('planned', 'approved') OR "
            "(plan_digest IS NOT NULL AND plan_summary IS NOT NULL))",
            name="planned_artifact_state",
        ),
        CheckConstraint(
            "(approved_by IS NULL AND approved_at IS NULL) OR "
            "(approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name="approval_state",
        ),
        CheckConstraint(
            "(status NOT IN ('applying', 'succeeded') OR "
            "(plan_digest IS NOT NULL AND approved_by IS NOT NULL))",
            name="approved_plan_required",
        ),
        CheckConstraint(
            "(status = 'failed' AND error_code IS NOT NULL) OR "
            "(status <> 'failed' AND error_code IS NULL)",
            name="error_state",
        ),
        CheckConstraint(
            "(status = 'succeeded' AND outputs IS NOT NULL AND outputs <> '{}'::jsonb) OR "
            "(status <> 'succeeded' AND outputs IS NULL)",
            name="outputs_state",
        ),
        ForeignKeyConstraint(
            ["organization_id", "stack_id"],
            ["terraform_stacks.organization_id", "terraform_stacks.id"],
            name="fk_terraform_run_stack",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("organization_id", "id", name="uq_terraform_run_org_id"),
        Index(
            "ix_terraform_runs_due",
            "created_at",
            postgresql_where=text(
                "status IN ('pending', 'running', 'planned', 'approved', 'applying')"
            ),
        ),
        Index(
            "uq_terraform_run_active_stack",
            "organization_id",
            "stack_id",
            unique=True,
            postgresql_where=text(
                "status IN ('pending', 'running', 'planned', 'approved', 'applying')"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column()
    stack_id: Mapped[UUID] = mapped_column()
    stack_revision: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))
    attempts: Mapped[int] = mapped_column(Integer)
    dispatch_generation: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None] = mapped_column(nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    plan_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    plan_storage_key: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    plan_summary: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outputs: Mapped[dict[str, str] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
