"""Persist request idempotency for retryable delivery creation."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261226_request_keys"
down_revision: str | Sequence[str] | None = "initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("builds", sa.Column("requester_id", sa.Uuid(), nullable=True))
    op.add_column("builds", sa.Column("request_key", sa.String(length=128), nullable=True))
    op.add_column("builds", sa.Column("request_fingerprint", sa.String(length=64), nullable=True))
    op.create_foreign_key(
        "fk_builds_requester_id_users",
        "builds",
        "users",
        ["requester_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "request_idempotency_state",
        "builds",
        "(requester_id IS NULL AND request_key IS NULL AND request_fingerprint IS NULL) OR "
        "(requester_id IS NOT NULL AND request_key IS NOT NULL "
        "AND request_fingerprint IS NOT NULL)",
    )
    op.create_index(
        "uq_builds_request_key",
        "builds",
        ["project_id", "requester_id", "request_key"],
        unique=True,
        postgresql_where=sa.text("request_key IS NOT NULL"),
    )

    op.add_column("deployments", sa.Column("requester_id", sa.Uuid(), nullable=True))
    op.add_column("deployments", sa.Column("request_kind", sa.String(length=32), nullable=True))
    op.add_column("deployments", sa.Column("request_key", sa.String(length=128), nullable=True))
    op.add_column(
        "deployments", sa.Column("request_fingerprint", sa.String(length=64), nullable=True)
    )
    op.create_foreign_key(
        "fk_deployments_requester_id_users",
        "deployments",
        "users",
        ["requester_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "request_idempotency_state",
        "deployments",
        "(requester_id IS NULL AND request_kind IS NULL AND request_key IS NULL "
        "AND request_fingerprint IS NULL) OR "
        "(requester_id IS NOT NULL AND request_kind IS NOT NULL AND request_key IS NOT NULL "
        "AND request_fingerprint IS NOT NULL)",
    )
    op.create_index(
        "uq_deployments_request_key",
        "deployments",
        ["project_id", "requester_id", "request_kind", "request_key"],
        unique=True,
        postgresql_where=sa.text("request_key IS NOT NULL"),
    )

    op.create_unique_constraint("uq_build_project_identity", "builds", ["project_id", "id"])
    op.create_table(
        "build_retry_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("build_id", sa.Uuid(), nullable=False),
        sa.Column("requester_id", sa.Uuid(), nullable=False),
        sa.Column("request_key", sa.String(length=128), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("generation >= 2", name="generation"),
        sa.ForeignKeyConstraint(
            ["project_id", "build_id"],
            ["builds.project_id", "builds.id"],
            name="fk_build_retry_request_build",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requester_id"],
            ["users.id"],
            name="fk_build_retry_requests_requester_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_build_retry_requests"),
        sa.UniqueConstraint(
            "project_id",
            "requester_id",
            "build_id",
            "request_key",
            name="uq_build_retry_requests_request_key",
        ),
    )

    op.create_table(
        "workflow_action_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("run_id", sa.String(length=20), nullable=True),
        sa.Column("failure_code", sa.String(length=100), nullable=True),
        sa.Column("failure_kind", sa.String(length=20), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("action IN ('trigger', 'retry', 'cancel')", name="action"),
        sa.CheckConstraint("state IN ('pending', 'completed', 'rejected')", name="state"),
        sa.CheckConstraint("run_id IS NULL OR run_id ~ '^[0-9]{1,20}$'", name="run_id"),
        sa.CheckConstraint(
            "(state = 'pending' AND run_id IS NULL AND completed_at IS NULL "
            "AND failure_code IS NULL AND failure_kind IS NULL) OR "
            "(state = 'completed' AND completed_at IS NOT NULL AND failure_code IS NULL "
            "AND failure_kind IS NULL) OR "
            "(state = 'rejected' AND run_id IS NULL AND completed_at IS NOT NULL "
            "AND failure_code IS NOT NULL AND failure_kind IS NOT NULL)",
            name="lifecycle",
        ),
        sa.CheckConstraint(
            "failure_kind IS NULL OR failure_kind IN "
            "('not_found', 'conflict', 'invalid', 'forbidden')",
            name="failure_kind",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "repository_id"],
            ["connected_repositories.project_id", "connected_repositories.id"],
            name="fk_workflow_action_request_repository_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name="fk_workflow_action_requests_actor_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_workflow_action_requests"),
        sa.UniqueConstraint(
            "project_id",
            "repository_id",
            "actor_id",
            "action",
            "idempotency_key",
            name="uq_workflow_action_request_key",
        ),
    )


def downgrade() -> None:
    op.drop_table("workflow_action_requests")
    op.drop_table("build_retry_requests")
    op.drop_constraint("uq_build_project_identity", "builds", type_="unique")
    op.drop_index("uq_deployments_request_key", table_name="deployments")
    op.drop_constraint("request_idempotency_state", "deployments", type_="check")
    op.drop_constraint("fk_deployments_requester_id_users", "deployments", type_="foreignkey")
    op.drop_column("deployments", "request_fingerprint")
    op.drop_column("deployments", "request_key")
    op.drop_column("deployments", "request_kind")
    op.drop_column("deployments", "requester_id")

    op.drop_index("uq_builds_request_key", table_name="builds")
    op.drop_constraint("request_idempotency_state", "builds", type_="check")
    op.drop_constraint("fk_builds_requester_id_users", "builds", type_="foreignkey")
    op.drop_column("builds", "request_fingerprint")
    op.drop_column("builds", "request_key")
    op.drop_column("builds", "requester_id")
