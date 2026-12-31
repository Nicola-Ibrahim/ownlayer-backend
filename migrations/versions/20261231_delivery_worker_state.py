"""Remove Worker execution state from Hub delivery projections."""

import sqlalchemy as sa
from alembic import op

revision = "20261231_delivery_worker_state"
down_revision = "20261231_worker_exec_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO worker_image_build_executions (
            build_id, generation, project_id, expected_version, execution_strategy,
            attempt, status, next_attempt_at, started_at, workflow_run_id,
            workflow_dispatch_started, cancellation_requested, completed_at, failure_code
        )
        SELECT id, generation, project_id, version, execution_strategy, attempts,
               CASE WHEN status = 'succeeded' THEN 'succeeded'
                    WHEN status = 'failed' THEN 'failed' ELSE 'pending' END,
               now(), started_at, external_workflow_run_id, started_at IS NOT NULL,
               status = 'cancelled' AND external_cancel_confirmed_at IS NULL,
               completed_at, failure_code
          FROM builds
         WHERE execution_strategy = 'customer_github_actions'
           AND external_workflow_run_id IS NOT NULL
        ON CONFLICT (build_id, generation) DO UPDATE
            SET workflow_run_id = COALESCE(
                worker_image_build_executions.workflow_run_id, EXCLUDED.workflow_run_id
            )
        """
    )
    op.execute(
        """
        INSERT INTO worker_deployment_executions (
            deployment_id, generation, expected_version, operation, project_id,
            environment_id, attempt, status, next_attempt_at, started_at,
            provider_workflow_run_id, completed_at
        )
        SELECT id, generation, version, 'workflow', project_id, NULL, attempts,
               CASE WHEN status IN ('ready', 'failed', 'cancelled', 'deleted')
                    THEN 'completed' ELSE 'pending' END,
               now(), started_at, external_workflow_run_id, completed_at
          FROM deployments
         WHERE execution_strategy = 'customer_github_actions'
           AND external_workflow_run_id IS NOT NULL
        ON CONFLICT (deployment_id, generation, expected_version, operation) DO UPDATE
            SET provider_workflow_run_id = COALESCE(
                worker_deployment_executions.provider_workflow_run_id,
                EXCLUDED.provider_workflow_run_id
            )
        """
    )
    op.drop_constraint(op.f("ck_builds_ck_builds_lifecycle_state"), "builds", type_="check")
    op.drop_constraint(
        op.f("ck_deployments_ck_deployments_lifecycle_state"), "deployments", type_="check"
    )
    op.drop_constraint(
        op.f("ck_deployments_ck_deployments_provider_execution"),
        "deployments",
        type_="check",
    )
    op.create_check_constraint(
        "execution_attempt_state",
        "deployments",
        "started_at IS NULL OR attempts >= 1",
    )
    op.drop_column("builds", "provider_reference")
    op.drop_column("deployments", "provider_reference")
    op.drop_constraint(
        op.f("ck_builds_ck_builds_external_workflow_run_id"), "builds", type_="check"
    )
    op.drop_constraint(
        op.f("ck_builds_ck_builds_external_run_strategy_state"), "builds", type_="check"
    )
    op.drop_constraint("uq_builds_repository_external_run", "builds", type_="unique")
    op.drop_column("builds", "external_workflow_run_id")
    op.drop_constraint(op.f("ck_builds_ck_builds_worker_claim_state"), "builds", type_="check")
    op.drop_constraint(op.f("ck_builds_ck_builds_worker_claim_expiry"), "builds", type_="check")
    op.drop_index("ix_builds_status_claim_expiry_created", table_name="builds")
    op.drop_column("builds", "claim_expires_at")
    op.drop_column("builds", "claim_token")

    op.drop_constraint(
        op.f("ck_deployments_ck_deployments_worker_claim"), "deployments", type_="check"
    )
    op.drop_constraint(
        op.f("ck_deployments_ck_deployments_claim_timeline"), "deployments", type_="check"
    )
    op.drop_constraint(
        op.f("ck_deployments_ck_deployments_execution_strategy_state"),
        "deployments",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_deployments_ck_deployments_external_observation_schedule"),
        "deployments",
        type_="check",
    )
    op.drop_column("deployments", "claim_expires_at")
    op.drop_column("deployments", "claim_token")
    op.drop_column("deployments", "next_observation_at")
    op.drop_column("deployments", "external_workflow_run_id")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_deployments_execution_attempt_state"), "deployments", type_="check")
    op.add_column("builds", sa.Column("provider_reference", sa.String(length=255)))
    op.add_column("deployments", sa.Column("provider_reference", sa.String(length=255)))
    op.execute(
        """
        UPDATE builds
           SET provider_reference = CASE
               WHEN execution_strategy = 'customer_github_actions'
                   THEN 'github-actions:' || id::text || ':' || generation::text
               ELSE 'worker-build:' || id::text || ':' || generation::text
           END
         WHERE started_at IS NOT NULL
        """
    )
    op.execute(
        """
        UPDATE deployments
           SET provider_reference = CASE
               WHEN execution_strategy = 'customer_github_actions'
                   THEN 'github-actions:' || id::text || ':' || generation::text
               ELSE 'worker:' || id::text
           END
         WHERE started_at IS NOT NULL
        """
    )
    op.create_check_constraint(
        "lifecycle_state",
        "builds",
        "(status = 'queued' AND started_at IS NULL AND completed_at IS NULL "
        "AND provider_reference IS NULL AND failure_code IS NULL) OR "
        "(status = 'running' AND started_at IS NOT NULL AND completed_at IS NULL "
        "AND provider_reference IS NOT NULL AND failure_code IS NULL) OR "
        "(status = 'succeeded' AND started_at IS NOT NULL AND completed_at IS NOT NULL "
        "AND provider_reference IS NOT NULL) OR "
        "(status = 'failed' AND started_at IS NOT NULL AND completed_at IS NOT NULL "
        "AND provider_reference IS NOT NULL AND failure_code IS NOT NULL) OR "
        "(status = 'cancelled' AND completed_at IS NOT NULL AND failure_code IS NULL)",
    )
    op.create_check_constraint(
        "provider_execution",
        "deployments",
        "(started_at IS NULL AND provider_reference IS NULL) OR "
        "(started_at IS NOT NULL AND provider_reference IS NOT NULL AND attempts >= 1)",
    )
    op.create_check_constraint(
        "lifecycle_state",
        "deployments",
        "(status = 'requested' AND started_at IS NULL AND endpoint_observed_at IS NULL "
        "AND ready_at IS NULL AND completed_at IS NULL AND deletion_requested_at IS NULL "
        "AND deleted_at IS NULL AND endpoint_url IS NULL AND routing_reference IS NULL "
        "AND failure_code IS NULL) OR "
        "(status = 'deploying' AND started_at IS NOT NULL AND endpoint_observed_at IS NULL "
        "AND ready_at IS NULL AND completed_at IS NULL AND deletion_requested_at IS NULL "
        "AND deleted_at IS NULL AND endpoint_url IS NULL AND routing_reference IS NULL "
        "AND failure_code IS NULL) OR "
        "(status = 'verifying' AND started_at IS NOT NULL AND endpoint_observed_at IS NOT NULL "
        "AND ready_at IS NULL AND completed_at IS NULL AND deletion_requested_at IS NULL "
        "AND deleted_at IS NULL AND endpoint_url IS NOT NULL AND routing_reference IS NOT NULL "
        "AND failure_code IS NULL) OR "
        "(status = 'ready' AND started_at IS NOT NULL AND endpoint_observed_at IS NOT NULL "
        "AND ready_at IS NOT NULL AND completed_at IS NULL AND deletion_requested_at IS NULL "
        "AND deleted_at IS NULL AND endpoint_url IS NOT NULL AND routing_reference IS NOT NULL "
        "AND failure_code IS NULL) OR "
        "(status = 'failed' AND completed_at IS NOT NULL AND endpoint_observed_at IS NULL "
        "AND ready_at IS NULL AND deletion_requested_at IS NULL AND deleted_at IS NULL "
        "AND endpoint_url IS NULL AND routing_reference IS NULL AND failure_code IS NOT NULL) OR "
        "(status = 'cancelled' AND completed_at IS NOT NULL AND endpoint_observed_at IS NULL "
        "AND ready_at IS NULL AND deletion_requested_at IS NULL AND deleted_at IS NULL "
        "AND endpoint_url IS NULL AND routing_reference IS NULL AND failure_code IS NULL) OR "
        "(status = 'deleting' AND deletion_requested_at IS NOT NULL "
        "AND endpoint_observed_at IS NULL AND ready_at IS NULL AND completed_at IS NULL "
        "AND deleted_at IS NULL AND endpoint_url IS NULL AND routing_reference IS NULL "
        "AND failure_code IS NULL) OR "
        "(status = 'deleted' AND deletion_requested_at IS NOT NULL AND deleted_at IS NOT NULL "
        "AND deleted_at >= deletion_requested_at AND endpoint_observed_at IS NULL "
        "AND ready_at IS NULL AND completed_at IS NULL AND endpoint_url IS NULL "
        "AND routing_reference IS NULL AND failure_code IS NULL)",
    )
    op.add_column("deployments", sa.Column("external_workflow_run_id", sa.String(length=20)))
    op.add_column(
        "deployments", sa.Column("next_observation_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute(
        """
        UPDATE deployments AS d
           SET external_workflow_run_id = e.provider_workflow_run_id
          FROM worker_deployment_executions AS e
         WHERE e.deployment_id = d.id
           AND e.generation = d.generation
           AND e.operation = 'workflow'
        """
    )
    op.create_check_constraint(
        "execution_strategy_state",
        "deployments",
        "(execution_strategy = 'hub_managed' AND project_environment_id IS NULL "
        "AND external_workflow_run_id IS NULL AND next_observation_at IS NULL) OR "
        "(execution_strategy = 'customer_github_actions' AND environment_id IS NULL "
        "AND project_environment_id IS NOT NULL AND "
        "(external_workflow_run_id IS NULL OR external_workflow_run_id ~ '^[0-9]{1,20}$'))",
    )
    op.create_check_constraint(
        "external_observation_schedule",
        "deployments",
        "next_observation_at IS NULL OR "
        "(execution_strategy = 'customer_github_actions' "
        "AND status IN ('deploying','verifying') AND started_at IS NOT NULL "
        "AND next_observation_at >= started_at)",
    )
    op.add_column("builds", sa.Column("external_workflow_run_id", sa.String(length=20)))
    op.execute(
        """
        UPDATE builds AS b
           SET external_workflow_run_id = e.workflow_run_id
          FROM worker_image_build_executions AS e
         WHERE e.build_id = b.id AND e.generation = b.generation
        """
    )
    op.create_check_constraint(
        "external_workflow_run_id",
        "builds",
        "external_workflow_run_id IS NULL OR external_workflow_run_id ~ '^[0-9]{1,20}$'",
    )
    op.create_check_constraint(
        "external_run_strategy_state",
        "builds",
        "(execution_strategy = 'hub_managed' AND external_workflow_run_id IS NULL) OR "
        "(execution_strategy = 'customer_github_actions' AND "
        "(status != 'succeeded' OR external_workflow_run_id IS NOT NULL))",
    )
    op.create_unique_constraint(
        "uq_builds_repository_external_run", "builds", ["repository_id", "external_workflow_run_id"]
    )
    op.add_column("deployments", sa.Column("claim_token", sa.Uuid(), nullable=True))
    op.add_column(
        "deployments", sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        "worker_claim",
        "deployments",
        "(execution_strategy = 'customer_github_actions' AND claim_token IS NULL "
        "AND claim_expires_at IS NULL) OR (execution_strategy = 'hub_managed' AND "
        "((status <> 'deploying' AND claim_token IS NULL AND claim_expires_at IS NULL) OR "
        "(claim_token IS NOT NULL AND claim_expires_at IS NOT NULL AND "
        "status IN ('deploying','verifying','deleting'))))",
    )
    op.create_check_constraint(
        "claim_timeline",
        "deployments",
        "claim_expires_at IS NULL OR claim_expires_at > created_at",
    )

    op.add_column("builds", sa.Column("claim_token", sa.Uuid(), nullable=True))
    op.add_column(
        "builds", sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        "worker_claim_state",
        "builds",
        "(status = 'running' AND execution_strategy = 'hub_managed' "
        "AND claim_token IS NOT NULL AND claim_expires_at IS NOT NULL) OR "
        "(status = 'running' AND execution_strategy = 'customer_github_actions' "
        "AND claim_token IS NULL AND claim_expires_at IS NULL) OR "
        "(status != 'running' AND claim_token IS NULL AND claim_expires_at IS NULL)",
    )
    op.create_check_constraint(
        "worker_claim_expiry",
        "builds",
        "claim_expires_at IS NULL OR claim_expires_at > started_at",
    )
    op.create_index(
        "ix_builds_status_claim_expiry_created",
        "builds",
        ["status", "claim_expires_at", "created_at"],
    )
