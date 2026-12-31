"""Create Worker-owned execution tables."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261231_worker_exec_tables"
down_revision = "20261231_resource_worker"
branch_labels = None
depends_on = None

_metadata = sa.MetaData()
_uuid = sa.Uuid(as_uuid=True)
_timestamp = sa.DateTime(timezone=True)


def _check(table: str, suffix: str, expression: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(expression, name=f"ck_{table}_{suffix}")


_image_build_executions = sa.Table(
    "worker_image_build_executions",
    _metadata,
    sa.Column("build_id", _uuid, primary_key=True),
    sa.Column("generation", sa.Integer, primary_key=True),
    sa.Column("project_id", _uuid, nullable=False),
    sa.Column("expected_version", sa.Integer, nullable=False),
    sa.Column("execution_strategy", sa.String(32), nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("next_attempt_at", _timestamp, nullable=False),
    sa.Column("started_at", _timestamp),
    sa.Column("claim_token", _uuid),
    sa.Column("claim_expires_at", _timestamp),
    sa.Column("failure_code", sa.String(80)),
    sa.Column("workflow_run_id", sa.String(20)),
    sa.Column("workflow_dispatch_started", sa.Boolean, nullable=False),
    sa.Column("cancellation_requested", sa.Boolean, nullable=False),
    sa.Column("completed_at", _timestamp),
    _check("worker_image_build_executions", "generation_positive", "generation >= 1"),
    _check("worker_image_build_executions", "version_nonnegative", "expected_version >= 0"),
    _check("worker_image_build_executions", "attempt_nonnegative", "attempt >= 0"),
    _check(
        "worker_image_build_executions",
        "status_valid",
        "status IN ('pending', 'running', 'succeeded', 'failed')",
    ),
    _check(
        "worker_image_build_executions",
        "execution_strategy_valid",
        "execution_strategy IN ('hub_managed', 'customer_github_actions')",
    ),
    _check(
        "worker_image_build_executions",
        "claim_state",
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
        "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
    ),
    sa.PrimaryKeyConstraint("build_id", "generation", name="pk_worker_image_build_executions"),
)
sa.Index(
    "ix_worker_image_build_executions_due",
    _image_build_executions.c.next_attempt_at,
    postgresql_where=sa.text("status IN ('pending', 'running')"),
)

_deployment_executions = sa.Table(
    "worker_deployment_executions",
    _metadata,
    sa.Column("deployment_id", _uuid, primary_key=True),
    sa.Column("generation", sa.Integer, primary_key=True),
    sa.Column("expected_version", sa.Integer, primary_key=True),
    sa.Column("operation", sa.String(16), primary_key=True),
    sa.Column("project_id", _uuid, nullable=False),
    sa.Column("environment_id", _uuid),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("next_attempt_at", _timestamp, nullable=False),
    sa.Column("started_at", _timestamp),
    sa.Column("provider_workflow_run_id", sa.String(20)),
    sa.Column("claim_token", _uuid),
    sa.Column("claim_expires_at", _timestamp),
    sa.Column("completed_at", _timestamp),
    _check("worker_deployment_executions", "generation_positive", "generation >= 1"),
    _check("worker_deployment_executions", "version_nonnegative", "expected_version >= 0"),
    _check("worker_deployment_executions", "attempt_nonnegative", "attempt >= 0"),
    _check(
        "worker_deployment_executions",
        "operation_valid",
        "operation IN ('deploying', 'verifying', 'deleting', 'workflow')",
    ),
    _check(
        "worker_deployment_executions",
        "status_valid",
        "status IN ('pending', 'running', 'completed')",
    ),
    _check(
        "worker_deployment_executions",
        "claim_state",
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
        "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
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
    _deployment_executions.c.next_attempt_at,
    postgresql_where=sa.text("status IN ('pending', 'running')"),
)

_resource_executions = sa.Table(
    "worker_resource_executions",
    _metadata,
    sa.Column("operation_id", _uuid, primary_key=True),
    sa.Column("resource_id", _uuid, nullable=False),
    sa.Column("installation_id", _uuid, nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("action", sa.String(20), nullable=False),
    sa.Column("target_id", sa.String(100), nullable=False),
    sa.Column("specification", JSONB, nullable=False),
    sa.Column("provider_id", sa.String(255)),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("backend_next_attempt_at", _timestamp, nullable=False),
    sa.Column("next_attempt_at", _timestamp, nullable=False),
    sa.Column("deadline_at", _timestamp, nullable=False),
    sa.Column("claim_token", _uuid),
    sa.Column("claim_expires_at", _timestamp),
    sa.Column("error_code", sa.String(80)),
    sa.Column("provider_endpoint", JSONB),
    sa.Column("provider_absent", sa.Boolean),
    sa.Column("created_at", _timestamp, nullable=False),
    sa.Column("completed_at", _timestamp),
    _check("worker_resource_executions", "generation_positive", "generation >= 1"),
    _check("worker_resource_executions", "attempt_nonnegative", "attempt >= 0"),
    _check(
        "worker_resource_executions",
        "action_valid",
        "action IN ('provision', 'delete', 'reconcile')",
    ),
    _check(
        "worker_resource_executions",
        "status_valid",
        "status IN ('pending', 'running', 'succeeded', 'failed')",
    ),
    _check(
        "worker_resource_executions",
        "claim_state",
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
        "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
    ),
    sa.PrimaryKeyConstraint("operation_id", name="pk_worker_resource_executions"),
)
sa.Index(
    "ix_worker_resource_executions_due",
    _resource_executions.c.next_attempt_at,
    postgresql_where=sa.text("status IN ('pending', 'running')"),
)
sa.Index("ix_worker_resource_executions_resource_id", _resource_executions.c.resource_id)

_server_configuration_executions = sa.Table(
    "server_configuration_executions",
    _metadata,
    sa.Column("operation_id", _uuid, primary_key=True),
    sa.Column("generation", sa.Integer, primary_key=True),
    sa.Column("expected_server_version", sa.Integer, nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False),
    sa.Column("claim_token", _uuid),
    sa.Column("claim_expires_at", _timestamp),
    sa.Column("next_attempt_at", _timestamp, nullable=False),
    sa.Column("deadline_at", _timestamp, nullable=False),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("outcome", JSONB),
    sa.Column("created_at", _timestamp, server_default=sa.func.now(), nullable=False),
    _check("server_configuration_executions", "generation_nonnegative", "generation >= 0"),
    _check(
        "server_configuration_executions",
        "server_version_nonnegative",
        "expected_server_version >= 0",
    ),
    _check("server_configuration_executions", "attempts_range", "attempts BETWEEN 0 AND 3"),
    _check(
        "server_configuration_executions",
        "status_valid",
        "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
    ),
    _check(
        "server_configuration_executions",
        "claim_state",
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
        "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
    ),
    sa.PrimaryKeyConstraint(
        "operation_id", "generation", name="pk_server_configuration_executions"
    ),
)
sa.Index(
    "ix_worker_server_configuration_due",
    _server_configuration_executions.c.next_attempt_at,
    postgresql_where=sa.text("status IN ('pending', 'running')"),
)

_server_verification_executions = sa.Table(
    "server_verification_executions",
    _metadata,
    sa.Column("operation_id", _uuid, primary_key=True),
    sa.Column("generation", sa.Integer, primary_key=True),
    sa.Column("expected_server_version", sa.Integer, nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False),
    sa.Column("claim_token", _uuid),
    sa.Column("claim_expires_at", _timestamp),
    sa.Column("next_attempt_at", _timestamp, nullable=False),
    sa.Column("deadline_at", _timestamp, nullable=False),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("outcome", sa.String(20)),
    sa.Column("error_code", sa.String(80)),
    sa.Column("observations", JSONB),
    sa.Column("created_at", _timestamp, server_default=sa.func.now(), nullable=False),
    _check("server_verification_executions", "generation_nonnegative", "generation >= 0"),
    _check(
        "server_verification_executions",
        "server_version_nonnegative",
        "expected_server_version >= 0",
    ),
    _check("server_verification_executions", "attempts_range", "attempts BETWEEN 0 AND 3"),
    _check(
        "server_verification_executions",
        "status_valid",
        "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
    ),
    _check(
        "server_verification_executions",
        "claim_state",
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
        "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
    ),
    sa.PrimaryKeyConstraint("operation_id", "generation", name="pk_server_verification_executions"),
)
sa.Index(
    "ix_worker_server_verification_due",
    _server_verification_executions.c.next_attempt_at,
    postgresql_where=sa.text("status IN ('pending', 'running')"),
)

_terraform_executions = sa.Table(
    "terraform_executions",
    _metadata,
    sa.Column("run_id", _uuid, primary_key=True),
    sa.Column("generation", sa.Integer, primary_key=True),
    sa.Column("stage", sa.String(16), primary_key=True),
    sa.Column("stack_revision", sa.Integer, nullable=False),
    sa.Column("stack_version", sa.Integer, nullable=False),
    sa.Column("connection_version", sa.Integer, nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False),
    sa.Column("claim_token", _uuid),
    sa.Column("claim_expires_at", _timestamp),
    sa.Column("next_attempt_at", _timestamp, nullable=False),
    sa.Column("deadline_at", _timestamp, nullable=False),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("outcome", JSONB),
    sa.Column("created_at", _timestamp, server_default=sa.func.now(), nullable=False),
    _check("terraform_executions", "generation_nonnegative", "generation >= 0"),
    _check("terraform_executions", "stack_revision_positive", "stack_revision >= 1"),
    _check("terraform_executions", "stack_version_positive", "stack_version >= 1"),
    _check(
        "terraform_executions",
        "connection_version_nonnegative",
        "connection_version >= 0",
    ),
    _check("terraform_executions", "attempts_range", "attempts BETWEEN 0 AND 5"),
    _check("terraform_executions", "stage_valid", "stage IN ('plan', 'apply')"),
    _check(
        "terraform_executions",
        "status_valid",
        "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
    ),
    _check(
        "terraform_executions",
        "claim_state",
        "(status = 'running' AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) "
        "OR (status <> 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
    ),
    sa.PrimaryKeyConstraint("run_id", "generation", "stage", name="pk_terraform_executions"),
)
sa.Index(
    "ix_worker_terraform_execution_due",
    _terraform_executions.c.next_attempt_at,
    postgresql_where=sa.text("status IN ('pending', 'running')"),
)

_WORKER_TABLES = (
    "worker_image_build_executions",
    "worker_deployment_executions",
    "worker_resource_executions",
    "server_configuration_executions",
    "server_verification_executions",
    "terraform_executions",
)


def upgrade() -> None:
    bind = op.get_bind()
    for table_name in _WORKER_TABLES:
        _metadata.tables[table_name].create(bind, checkfirst=True)
    op.execute(
        """
        INSERT INTO worker_image_build_executions (
            build_id, generation, project_id, expected_version, execution_strategy,
            attempt, status, next_attempt_at, started_at, workflow_run_id,
            workflow_dispatch_started, cancellation_requested
        )
        SELECT id, generation, project_id, version, execution_strategy,
               attempts, 'pending', now(), started_at, external_workflow_run_id,
               started_at IS NOT NULL,
               status = 'cancelled' AND external_cancel_confirmed_at IS NULL
          FROM builds
         WHERE execution_strategy = 'customer_github_actions'
           AND status IN ('queued', 'running', 'cancelled')
        ON CONFLICT (build_id, generation) DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO worker_deployment_executions (
            deployment_id, generation, expected_version, operation, project_id,
            environment_id, attempt, status, next_attempt_at, started_at,
            provider_workflow_run_id
        )
        SELECT id, generation, version, 'workflow', project_id, NULL,
               attempts, 'pending', now(), started_at, external_workflow_run_id
          FROM deployments
         WHERE execution_strategy = 'customer_github_actions'
           AND status IN ('requested', 'deploying', 'verifying')
        ON CONFLICT (deployment_id, generation, expected_version, operation) DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO worker_image_build_executions (
            build_id, generation, project_id, expected_version, execution_strategy,
            attempt, status, next_attempt_at, started_at, workflow_dispatch_started,
            cancellation_requested
        )
        SELECT id, generation, project_id, version, execution_strategy,
               attempts, 'pending', now(), started_at, false, false
          FROM builds
         WHERE execution_strategy = 'hub_managed'
           AND status IN ('queued', 'running')
        ON CONFLICT (build_id, generation) DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO worker_deployment_executions (
            deployment_id, generation, expected_version, operation, project_id,
            environment_id, attempt, status, next_attempt_at, started_at
        )
        SELECT id, generation, version,
               CASE WHEN status = 'requested' THEN 'deploying' ELSE status END,
               project_id, environment_id, attempts, 'pending', now(), started_at
          FROM deployments
         WHERE execution_strategy = 'hub_managed'
           AND status IN ('requested', 'deploying', 'verifying', 'deleting')
        ON CONFLICT (deployment_id, generation, expected_version, operation) DO NOTHING
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    for table_name in reversed(_WORKER_TABLES):
        _metadata.tables[table_name].drop(bind, checkfirst=True)
