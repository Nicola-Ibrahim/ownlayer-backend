"""Create Worker-owned resource provider execution state."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261230_02"
down_revision = "20261230_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "worker_resource_executions",
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("target_id", sa.String(length=100), nullable=False),
        sa.Column("specification", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("provider_id", sa.String(length=255), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("provider_endpoint", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("provider_absent", sa.Boolean(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("generation >= 1", name="generation_positive"),
        sa.CheckConstraint("attempt >= 0", name="attempt_nonnegative"),
        sa.CheckConstraint("action IN ('provision', 'delete', 'reconcile')", name="action_valid"),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')", name="status_valid"
        ),
        sa.CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        sa.PrimaryKeyConstraint("operation_id", name="pk_worker_resource_executions"),
    )
    op.create_index(
        "ix_worker_resource_executions_resource_id",
        "worker_resource_executions",
        ["resource_id"],
    )
    op.create_index(
        "ix_worker_resource_executions_due",
        "worker_resource_executions",
        ["next_attempt_at"],
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("ix_worker_resource_executions_due", table_name="worker_resource_executions")
    op.drop_index(
        "ix_worker_resource_executions_resource_id", table_name="worker_resource_executions"
    )
    op.drop_table("worker_resource_executions")
