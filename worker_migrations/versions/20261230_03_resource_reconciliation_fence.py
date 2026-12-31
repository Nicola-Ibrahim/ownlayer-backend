"""Fence Worker rearm of terminal resource executions by Backend acceptance cycle."""

import sqlalchemy as sa
from alembic import op

revision = "20261230_03"
down_revision = "20261230_02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "worker_resource_executions",
        sa.Column("backend_next_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE worker_resource_executions "
        "SET backend_next_attempt_at = created_at "
        "WHERE backend_next_attempt_at IS NULL"
    )
    op.alter_column("worker_resource_executions", "backend_next_attempt_at", nullable=False)


def downgrade() -> None:
    op.drop_column("worker_resource_executions", "backend_next_attempt_at")
