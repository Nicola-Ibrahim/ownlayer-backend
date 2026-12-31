"""Create Worker-owned server configuration and Terraform execution records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261230_01"
down_revision = "20261229_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "server_configuration_executions",
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("expected_server_version", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("outcome", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("generation >= 0", name="generation_nonnegative"),
        sa.CheckConstraint("expected_server_version >= 0", name="server_version_nonnegative"),
        sa.CheckConstraint("attempts BETWEEN 0 AND 3", name="attempts_range"),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
            name="status_valid",
        ),
        sa.CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        sa.PrimaryKeyConstraint(
            "operation_id", "generation", name="pk_server_configuration_executions"
        ),
    )
    op.create_index(
        "ix_worker_server_configuration_due",
        "server_configuration_executions",
        ["next_attempt_at"],
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )
    op.create_table(
        "terraform_executions",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False),
        sa.Column("stack_revision", sa.Integer(), nullable=False),
        sa.Column("stack_version", sa.Integer(), nullable=False),
        sa.Column("connection_version", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("outcome", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("generation >= 0", name="generation_nonnegative"),
        sa.CheckConstraint("stack_revision >= 1", name="stack_revision_positive"),
        sa.CheckConstraint("stack_version >= 1", name="stack_version_positive"),
        sa.CheckConstraint("connection_version >= 0", name="connection_version_nonnegative"),
        sa.CheckConstraint("attempts BETWEEN 0 AND 5", name="attempts_range"),
        sa.CheckConstraint("stage IN ('plan', 'apply')", name="stage_valid"),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
            name="status_valid",
        ),
        sa.CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        sa.PrimaryKeyConstraint("run_id", "generation", "stage", name="pk_terraform_executions"),
    )
    op.create_index(
        "ix_worker_terraform_execution_due",
        "terraform_executions",
        ["next_attempt_at"],
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("ix_worker_terraform_execution_due", table_name="terraform_executions")
    op.drop_table("terraform_executions")
    op.drop_index(
        "ix_worker_server_configuration_due", table_name="server_configuration_executions"
    )
    op.drop_table("server_configuration_executions")
