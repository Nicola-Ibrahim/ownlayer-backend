"""Represent unresolved GitHub workflow action outcomes explicitly.

Revision ID: 20261226_workflow_uncertain
Revises: 20261226_request_keys
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261226_workflow_uncertain"
down_revision: str | Sequence[str] | None = "20261226_request_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("state", "workflow_action_requests", type_="check")
    op.create_check_constraint(
        "state",
        "workflow_action_requests",
        "state IN ('pending', 'completed', 'rejected', 'uncertain')",
    )
    op.drop_constraint("lifecycle", "workflow_action_requests", type_="check")
    op.create_check_constraint(
        "lifecycle",
        "workflow_action_requests",
        "(state = 'pending' AND run_id IS NULL AND completed_at IS NULL "
        "AND failure_code IS NULL AND failure_kind IS NULL) OR "
        "(state = 'uncertain' AND run_id IS NULL AND completed_at IS NOT NULL "
        "AND failure_code IS NULL AND failure_kind IS NULL) OR "
        "(state = 'completed' AND completed_at IS NOT NULL AND failure_code IS NULL "
        "AND failure_kind IS NULL) OR "
        "(state = 'rejected' AND run_id IS NULL AND completed_at IS NOT NULL "
        "AND failure_code IS NOT NULL AND failure_kind IS NOT NULL)",
    )


def downgrade() -> None:
    unresolved = op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM workflow_action_requests WHERE state = 'uncertain')")
    )
    if unresolved:
        raise RuntimeError(
            "Resolve uncertain workflow actions before downgrading the workflow request schema."
        )
    op.drop_constraint("lifecycle", "workflow_action_requests", type_="check")
    op.create_check_constraint(
        "lifecycle",
        "workflow_action_requests",
        "(state = 'pending' AND run_id IS NULL AND completed_at IS NULL "
        "AND failure_code IS NULL AND failure_kind IS NULL) OR "
        "(state = 'completed' AND completed_at IS NOT NULL AND failure_code IS NULL "
        "AND failure_kind IS NULL) OR "
        "(state = 'rejected' AND run_id IS NULL AND completed_at IS NOT NULL "
        "AND failure_code IS NOT NULL AND failure_kind IS NOT NULL)",
    )
    op.drop_constraint("state", "workflow_action_requests", type_="check")
    op.create_check_constraint(
        "state",
        "workflow_action_requests",
        "state IN ('pending', 'completed', 'rejected')",
    )
