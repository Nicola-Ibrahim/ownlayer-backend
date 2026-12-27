"""Preserve immutable TTL on resource idempotency records.

Revision ID: 20261227_resource_request_ttl
Revises: 20261227_remove_workflow_actions
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261227_resource_request_ttl"
down_revision: str | Sequence[str] | None = "20261227_remove_workflow_actions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Historical lease expiration may have changed through renewal, so old
    # request TTL values cannot be reconstructed safely.
    op.add_column(
        "idempotency_records",
        sa.Column("requested_ttl_seconds", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("idempotency_records", "requested_ttl_seconds")
