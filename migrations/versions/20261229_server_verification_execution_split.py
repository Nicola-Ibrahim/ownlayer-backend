"""Allow Backend-projected running state without a Worker-owned claim token."""

import sqlalchemy as sa
from alembic import op

revision = "20261229_server_verify_split"
down_revision = "20261228_durable_mutations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "customer_vps_verifications",
        sa.Column("execution_protocol", sa.String(length=12), server_default="v1", nullable=False),
    )
    op.create_check_constraint(
        "execution_protocol_valid",
        "customer_vps_verifications",
        "execution_protocol IN ('v1', 'v2')",
    )
    op.drop_constraint(
        "ck_customer_vps_verifications_claim_state",
        "customer_vps_verifications",
        type_="check",
    )
    op.create_check_constraint(
        "claim_state",
        "customer_vps_verifications",
        "(claim_token IS NULL AND claim_expires_at IS NULL) OR "
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL)",
    )


def downgrade() -> None:
    bind = op.get_bind()
    v2_operations = bind.execute(
        sa.text("SELECT count(*) FROM customer_vps_verifications WHERE execution_protocol = 'v2'")
    ).scalar_one()
    if v2_operations:
        raise RuntimeError("Cannot downgrade while v2 server verification operations exist")
    op.drop_constraint(
        op.f("ck_customer_vps_verifications_execution_protocol_valid"),
        "customer_vps_verifications",
        type_="check",
    )
    op.drop_column("customer_vps_verifications", "execution_protocol")
    op.drop_constraint(
        op.f("ck_customer_vps_verifications_claim_state"),
        "customer_vps_verifications",
        type_="check",
    )
    op.create_check_constraint(
        "claim_state",
        "customer_vps_verifications",
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
        "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
    )
