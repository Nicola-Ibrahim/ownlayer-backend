"""Remove standalone workflow requests and redundant resource request hashes.

Revision ID: 20261227_remove_workflow_actions
Revises: 20261226_simplify_fingerprints
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261227_remove_workflow_actions"
down_revision: str | Sequence[str] | None = "20261226_simplify_fingerprints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "DO $$ BEGIN IF EXISTS (SELECT 1 FROM workflow_action_requests "
            "WHERE state IN ('pending', 'uncertain')) THEN RAISE EXCEPTION "
            "'Resolve pending or uncertain standalone workflow actions before "
            "removing their ledger'; "
            "END IF; END $$"
        )
    )

    # This ledger only recorded direct workflow mutations. Retained build and
    # deployment execution records use their own tables and have no FK here.
    op.drop_table("workflow_action_requests")
    op.drop_column("idempotency_records", "request_hash")


def downgrade() -> None:
    op.execute(
        sa.text(
            "DO $$ BEGIN IF EXISTS (SELECT 1 FROM idempotency_records) THEN RAISE EXCEPTION "
            "'Cannot restore resource request hashes after resource fingerprints were removed'; "
            "END IF; END $$"
        )
    )
    op.add_column(
        "idempotency_records",
        sa.Column("request_hash", sa.String(length=64), nullable=False),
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
        sa.CheckConstraint(
            "state IN ('pending', 'completed', 'rejected', 'uncertain')", name="state"
        ),
        sa.CheckConstraint("run_id IS NULL OR run_id ~ '^[0-9]{1,20}$'", name="run_id"),
        sa.CheckConstraint(
            "(state = 'pending' AND run_id IS NULL AND completed_at IS NULL "
            "AND failure_code IS NULL AND failure_kind IS NULL) OR "
            "(state = 'uncertain' AND run_id IS NULL AND completed_at IS NOT NULL "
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
