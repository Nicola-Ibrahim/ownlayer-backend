"""Create Worker-owned execution tables."""

from alembic import op

from worker.persistence import deployment_execution as _deployment_execution
from worker.persistence import image_build_execution as _image_build_execution
from worker.persistence import resource_execution_models as _resource_execution
from worker.persistence import server_configuration as _server_configuration
from worker.persistence import server_verification as _server_verification
from worker.persistence import terraform_execution as _terraform_execution
from worker.persistence.base import WorkerBase

revision = "20261231_worker_exec_tables"
down_revision = "20261231_resource_worker"
branch_labels = None
depends_on = None

_WORKER_TABLES = (
    "worker_image_build_executions",
    "worker_deployment_executions",
    "worker_resource_executions",
    "server_configuration_executions",
    "server_verification_executions",
    "terraform_executions",
)


def upgrade() -> None:
    _ = (
        _resource_execution,
        _image_build_execution,
        _deployment_execution,
        _server_configuration,
        _server_verification,
        _terraform_execution,
    )
    bind = op.get_bind()
    for table_name in _WORKER_TABLES:
        WorkerBase.metadata.tables[table_name].create(bind, checkfirst=True)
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
        WorkerBase.metadata.tables[table_name].drop(bind, checkfirst=True)
