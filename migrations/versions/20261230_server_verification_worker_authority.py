"""Remove Backend-owned Worker execution state after V1 work is drained."""

import sqlalchemy as sa
from alembic import op

revision = "20261230_server_verify_worker"
down_revision = "20261229_server_verify_split"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    active_legacy_operations = bind.execute(
        sa.text(
            "SELECT count(*) FROM customer_vps_verifications "
            "WHERE execution_protocol = 'v1' AND status IN ('pending', 'running')"
        )
    ).scalar_one()
    unpublished_legacy_messages = bind.execute(
        sa.text(
            "SELECT count(*) FROM outbox_messages "
            "WHERE topic = 'server.verify.v1' AND status <> 'published'"
        )
    ).scalar_one()
    if active_legacy_operations or unpublished_legacy_messages:
        raise RuntimeError(
            "Cannot remove V1 server verification while active operations or unpublished "
            "messages remain"
        )

    op.drop_index("ix_customer_vps_verifications_due", table_name="customer_vps_verifications")
    op.drop_constraint("execution_protocol_valid", "customer_vps_verifications", type_="check")
    op.drop_constraint("claim_state", "customer_vps_verifications", type_="check")
    op.drop_column("customer_vps_verifications", "execution_protocol")
    op.drop_column("customer_vps_verifications", "claim_token")
    op.drop_column("customer_vps_verifications", "claim_expires_at")
    op.drop_column("customer_vps_verifications", "next_attempt_at")


def downgrade() -> None:
    op.add_column(
        "customer_vps_verifications",
        sa.Column(
            "execution_protocol",
            sa.String(length=12),
            server_default="v2",
            nullable=False,
        ),
    )
    op.add_column(
        "customer_vps_verifications",
        sa.Column("claim_token", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "customer_vps_verifications",
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "customer_vps_verifications",
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        sa.text(
            "UPDATE customer_vps_verifications SET next_attempt_at = created_at "
            "WHERE next_attempt_at IS NULL"
        )
    )
    op.alter_column("customer_vps_verifications", "next_attempt_at", nullable=False)
    op.create_check_constraint(
        "execution_protocol_valid",
        "customer_vps_verifications",
        "execution_protocol IN ('v1', 'v2')",
    )
    op.create_check_constraint(
        "claim_state",
        "customer_vps_verifications",
        "(claim_token IS NULL AND claim_expires_at IS NULL) OR "
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL)",
    )
    op.create_index(
        "ix_customer_vps_verifications_due",
        "customer_vps_verifications",
        ["next_attempt_at", "created_at"],
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )
