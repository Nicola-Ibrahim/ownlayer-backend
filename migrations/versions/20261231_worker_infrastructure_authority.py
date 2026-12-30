"""Remove Backend claims for Worker-owned configuration and Terraform work."""

import sqlalchemy as sa
from alembic import op

revision = "20261231_worker_infra"
down_revision = "20261230_server_verify_worker"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    active_configuration = bind.execute(
        sa.text(
            "SELECT count(*) FROM customer_vps_configurations "
            "WHERE status IN ('pending', 'running')"
        )
    ).scalar_one()
    active_terraform = bind.execute(
        sa.text(
            "SELECT count(*) FROM terraform_runs "
            "WHERE status IN ('pending', 'running', 'approved', 'applying')"
        )
    ).scalar_one()
    unpublished_commands = bind.execute(
        sa.text(
            "SELECT count(*) FROM outbox_messages "
            "WHERE topic IN ('server.configure.v1', 'terraform.plan.v1', 'terraform.apply.v1') "
            "AND status <> 'published'"
        )
    ).scalar_one()
    if active_configuration or active_terraform or unpublished_commands:
        raise RuntimeError(
            "Cannot move server configuration and Terraform execution to Worker while "
            "legacy operations or unpublished commands remain. Pause new requests and drain "
            "active work, the outbox and broker queues before upgrading."
        )

    op.drop_index("ix_customer_vps_configurations_due", table_name="customer_vps_configurations")
    op.drop_index("uq_customer_vps_configuration_active", table_name="customer_vps_configurations")
    op.drop_constraint(
        "ck_customer_vps_configurations_claim_state",
        "customer_vps_configurations",
        type_="check",
    )
    op.drop_constraint(
        "ck_customer_vps_configurations_status_valid",
        "customer_vps_configurations",
        type_="check",
    )
    op.drop_constraint(
        "ck_customer_vps_configurations_completion_state",
        "customer_vps_configurations",
        type_="check",
    )
    op.drop_column("customer_vps_configurations", "claim_token")
    op.drop_column("customer_vps_configurations", "claim_expires_at")
    op.create_check_constraint(
        "ck_customer_vps_configurations_status_valid",
        "customer_vps_configurations",
        "status IN ('pending', 'succeeded', 'failed', 'cancelled')",
    )
    op.create_check_constraint(
        "ck_customer_vps_configurations_completion_state",
        "customer_vps_configurations",
        "(status IN ('succeeded', 'failed', 'cancelled') AND completed_at IS NOT NULL) OR "
        "(status = 'pending' AND completed_at IS NULL)",
    )
    op.create_index(
        "ix_customer_vps_configurations_due",
        "customer_vps_configurations",
        ["next_attempt_at", "created_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "uq_customer_vps_configuration_active",
        "customer_vps_configurations",
        ["organization_id", "server_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.drop_index("ix_terraform_runs_due", table_name="terraform_runs")
    op.drop_index("uq_terraform_run_active_stack", table_name="terraform_runs")
    op.drop_constraint("ck_terraform_runs_claim_state", "terraform_runs", type_="check")
    op.drop_constraint("ck_terraform_runs_status_valid", "terraform_runs", type_="check")
    op.drop_constraint("ck_terraform_runs_approved_plan_required", "terraform_runs", type_="check")
    op.drop_column("terraform_runs", "claim_token")
    op.drop_column("terraform_runs", "claim_expires_at")
    op.create_check_constraint(
        "ck_terraform_runs_status_valid",
        "terraform_runs",
        "status IN ('pending', 'planned', 'approved', 'succeeded', 'failed', 'stale')",
    )
    op.create_check_constraint(
        "ck_terraform_runs_approved_plan_required",
        "terraform_runs",
        "(status <> 'succeeded' OR (plan_digest IS NOT NULL AND approved_by IS NOT NULL))",
    )
    active_statuses = "status IN ('pending', 'planned', 'approved')"
    op.create_index(
        "ix_terraform_runs_due",
        "terraform_runs",
        ["created_at"],
        postgresql_where=sa.text(active_statuses),
    )
    op.create_index(
        "uq_terraform_run_active_stack",
        "terraform_runs",
        ["organization_id", "stack_id"],
        unique=True,
        postgresql_where=sa.text(active_statuses),
    )


def downgrade() -> None:
    op.drop_index("ix_customer_vps_configurations_due", table_name="customer_vps_configurations")
    op.drop_index("uq_customer_vps_configuration_active", table_name="customer_vps_configurations")
    op.drop_constraint(
        "ck_customer_vps_configurations_completion_state",
        "customer_vps_configurations",
        type_="check",
    )
    op.drop_constraint(
        "ck_customer_vps_configurations_status_valid",
        "customer_vps_configurations",
        type_="check",
    )
    op.add_column("customer_vps_configurations", sa.Column("claim_token", sa.Uuid(), nullable=True))
    op.add_column(
        "customer_vps_configurations",
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_customer_vps_configurations_status_valid",
        "customer_vps_configurations",
        "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
    )
    op.create_check_constraint(
        "ck_customer_vps_configurations_completion_state",
        "customer_vps_configurations",
        "(status IN ('succeeded', 'failed', 'cancelled') AND completed_at IS NOT NULL) OR "
        "(status IN ('pending', 'running') AND completed_at IS NULL)",
    )
    op.create_check_constraint(
        "ck_customer_vps_configurations_claim_state",
        "customer_vps_configurations",
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) OR "
        "(status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
    )
    op.create_index(
        "ix_customer_vps_configurations_due",
        "customer_vps_configurations",
        ["next_attempt_at", "created_at"],
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )
    op.create_index(
        "uq_customer_vps_configuration_active",
        "customer_vps_configurations",
        ["organization_id", "server_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )

    op.drop_index("ix_terraform_runs_due", table_name="terraform_runs")
    op.drop_index("uq_terraform_run_active_stack", table_name="terraform_runs")
    op.drop_constraint("ck_terraform_runs_approved_plan_required", "terraform_runs", type_="check")
    op.drop_constraint("ck_terraform_runs_status_valid", "terraform_runs", type_="check")
    op.add_column("terraform_runs", sa.Column("claim_token", sa.Uuid(), nullable=True))
    op.add_column(
        "terraform_runs", sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        "ck_terraform_runs_status_valid",
        "terraform_runs",
        "status IN ('pending', 'running', 'planned', 'approved', 'applying', "
        "'succeeded', 'failed', 'stale')",
    )
    op.create_check_constraint(
        "ck_terraform_runs_approved_plan_required",
        "terraform_runs",
        "(status NOT IN ('applying', 'succeeded') OR "
        "(plan_digest IS NOT NULL AND approved_by IS NOT NULL))",
    )
    op.create_check_constraint(
        "ck_terraform_runs_claim_state",
        "terraform_runs",
        "(status IN ('running', 'applying') AND claim_token IS NOT NULL "
        "AND claim_expires_at IS NOT NULL) OR "
        "(status NOT IN ('running', 'applying') AND claim_token IS NULL "
        "AND claim_expires_at IS NULL)",
    )
    old_active_statuses = "status IN ('pending', 'running', 'planned', 'approved', 'applying')"
    op.create_index(
        "ix_terraform_runs_due",
        "terraform_runs",
        ["created_at"],
        postgresql_where=sa.text(old_active_statuses),
    )
    op.create_index(
        "uq_terraform_run_active_stack",
        "terraform_runs",
        ["organization_id", "stack_id"],
        unique=True,
        postgresql_where=sa.text(old_active_statuses),
    )
