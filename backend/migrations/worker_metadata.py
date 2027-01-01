"""Current Worker-owned schema registered with the canonical Alembic metadata."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.schema import MetaData

WORKER_TABLE_NAMES = frozenset(
    {
        "worker_image_build_executions",
        "worker_deployment_executions",
        "worker_resource_executions",
        "server_configuration_executions",
        "server_verification_executions",
        "terraform_executions",
    }
)
WORKER_CUTOVER_TABLE_NAMES = ("outbox_messages", *sorted(WORKER_TABLE_NAMES))


def register_worker_tables(metadata: MetaData) -> None:
    """Register Worker tables without importing Worker runtime mappings."""
    existing = WORKER_TABLE_NAMES & metadata.tables.keys()
    if existing:
        if existing == WORKER_TABLE_NAMES:
            return
        raise RuntimeError("Worker migration metadata is only partially registered")

    timestamp = sa.DateTime(timezone=True)
    uuid = sa.Uuid(as_uuid=True)

    image_builds = sa.Table(
        "worker_image_build_executions",
        metadata,
        sa.Column("build_id", uuid, primary_key=True),
        sa.Column("generation", sa.Integer, primary_key=True),
        sa.Column("project_id", uuid, nullable=False),
        sa.Column("expected_version", sa.Integer, nullable=False),
        sa.Column("execution_strategy", sa.String(32), nullable=False),
        sa.Column("attempt", sa.Integer, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("next_attempt_at", timestamp, nullable=False),
        sa.Column("started_at", timestamp),
        sa.Column("claim_token", uuid),
        sa.Column("claim_expires_at", timestamp),
        sa.Column("failure_code", sa.String(80)),
        sa.Column("workflow_run_id", sa.String(20)),
        sa.Column("workflow_dispatch_started", sa.Boolean, nullable=False),
        sa.Column("cancellation_requested", sa.Boolean, nullable=False),
        sa.Column("completed_at", timestamp),
        sa.CheckConstraint("generation >= 1", name="generation_positive"),
        sa.CheckConstraint("expected_version >= 0", name="version_nonnegative"),
        sa.CheckConstraint("attempt >= 0", name="attempt_nonnegative"),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')", name="status_valid"
        ),
        sa.CheckConstraint(
            "execution_strategy IN ('hub_managed', 'customer_github_actions')",
            name="execution_strategy_valid",
        ),
        sa.CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        sa.PrimaryKeyConstraint("build_id", "generation", name="pk_worker_image_build_executions"),
    )
    sa.Index(
        "ix_worker_image_build_executions_due",
        image_builds.c.next_attempt_at,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )

    deployments = sa.Table(
        "worker_deployment_executions",
        metadata,
        sa.Column("deployment_id", uuid, primary_key=True),
        sa.Column("generation", sa.Integer, primary_key=True),
        sa.Column("expected_version", sa.Integer, primary_key=True),
        sa.Column("operation", sa.String(16), primary_key=True),
        sa.Column("project_id", uuid, nullable=False),
        sa.Column("environment_id", uuid),
        sa.Column("attempt", sa.Integer, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("next_attempt_at", timestamp, nullable=False),
        sa.Column("started_at", timestamp),
        sa.Column("provider_workflow_run_id", sa.String(20)),
        sa.Column("claim_token", uuid),
        sa.Column("claim_expires_at", timestamp),
        sa.Column("completed_at", timestamp),
        sa.CheckConstraint("generation >= 1", name="generation_positive"),
        sa.CheckConstraint("expected_version >= 0", name="version_nonnegative"),
        sa.CheckConstraint("attempt >= 0", name="attempt_nonnegative"),
        sa.CheckConstraint(
            "operation IN ('deploying', 'verifying', 'deleting', 'workflow')",
            name="operation_valid",
        ),
        sa.CheckConstraint("status IN ('pending', 'running', 'completed')", name="status_valid"),
        sa.CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
            name="claim_state",
        ),
        sa.PrimaryKeyConstraint(
            "deployment_id",
            "generation",
            "expected_version",
            "operation",
            name="pk_worker_deployment_executions",
        ),
    )
    sa.Index(
        "ix_worker_deployment_executions_due",
        deployments.c.next_attempt_at,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )

    resources = sa.Table(
        "worker_resource_executions",
        metadata,
        sa.Column("operation_id", uuid, primary_key=True),
        sa.Column("resource_id", uuid, nullable=False),
        sa.Column("installation_id", uuid, nullable=False),
        sa.Column("generation", sa.Integer, nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("target_id", sa.String(100), nullable=False),
        sa.Column("specification", JSONB, nullable=False),
        sa.Column("provider_id", sa.String(255)),
        sa.Column("attempt", sa.Integer, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("backend_next_attempt_at", timestamp, nullable=False),
        sa.Column("next_attempt_at", timestamp, nullable=False),
        sa.Column("deadline_at", timestamp, nullable=False),
        sa.Column("claim_token", uuid),
        sa.Column("claim_expires_at", timestamp),
        sa.Column("error_code", sa.String(80)),
        sa.Column("provider_endpoint", JSONB),
        sa.Column("provider_absent", sa.Boolean),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("completed_at", timestamp),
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
    sa.Index(
        "ix_worker_resource_executions_due",
        resources.c.next_attempt_at,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )
    sa.Index("ix_worker_resource_executions_resource_id", resources.c.resource_id)

    server_configuration = sa.Table(
        "server_configuration_executions",
        metadata,
        sa.Column("operation_id", uuid, primary_key=True),
        sa.Column("generation", sa.Integer, primary_key=True),
        sa.Column("expected_server_version", sa.Integer, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("claim_token", uuid),
        sa.Column("claim_expires_at", timestamp),
        sa.Column("next_attempt_at", timestamp, nullable=False),
        sa.Column("deadline_at", timestamp, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("outcome", JSONB),
        sa.Column("created_at", timestamp, server_default=sa.func.now(), nullable=False),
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
    sa.Index(
        "ix_worker_server_configuration_due",
        server_configuration.c.next_attempt_at,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )

    server_verification = sa.Table(
        "server_verification_executions",
        metadata,
        sa.Column("operation_id", uuid, primary_key=True),
        sa.Column("generation", sa.Integer, primary_key=True),
        sa.Column("expected_server_version", sa.Integer, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("claim_token", uuid),
        sa.Column("claim_expires_at", timestamp),
        sa.Column("next_attempt_at", timestamp, nullable=False),
        sa.Column("deadline_at", timestamp, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("outcome", sa.String(20)),
        sa.Column("error_code", sa.String(80)),
        sa.Column("observations", JSONB),
        sa.Column("created_at", timestamp, server_default=sa.func.now(), nullable=False),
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
            "operation_id", "generation", name="pk_server_verification_executions"
        ),
    )
    sa.Index(
        "ix_worker_server_verification_due",
        server_verification.c.next_attempt_at,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )

    terraform = sa.Table(
        "terraform_executions",
        metadata,
        sa.Column("run_id", uuid, primary_key=True),
        sa.Column("generation", sa.Integer, primary_key=True),
        sa.Column("stage", sa.String(16), primary_key=True),
        sa.Column("stack_revision", sa.Integer, nullable=False),
        sa.Column("stack_version", sa.Integer, nullable=False),
        sa.Column("connection_version", sa.Integer, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("claim_token", uuid),
        sa.Column("claim_expires_at", timestamp),
        sa.Column("next_attempt_at", timestamp, nullable=False),
        sa.Column("deadline_at", timestamp, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("outcome", JSONB),
        sa.Column("created_at", timestamp, server_default=sa.func.now(), nullable=False),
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
    sa.Index(
        "ix_worker_terraform_execution_due",
        terraform.c.next_attempt_at,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )
