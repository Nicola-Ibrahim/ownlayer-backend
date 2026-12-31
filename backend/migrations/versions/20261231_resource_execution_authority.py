"""Rearm accepted resource operations for Worker-owned execution records."""

from alembic import op
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from hub.infra.persistence.resources.models import ResourceOperationRow
from ownlayer_contracts.resources import resource_operation
from shared.outbox.model import OutboxMessage

revision = "20261231_resource_worker"
down_revision = "20261231_worker_infra"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    operations = connection.execute(
        select(ResourceOperationRow.id, ResourceOperationRow.attempts).where(
            ResourceOperationRow.status.in_(("pending", "running"))
        )
    )
    for operation_id, attempts in operations:
        message = resource_operation(operation_id, attempts)
        connection.execute(
            insert(OutboxMessage)
            .values(
                id=message.message_id,
                topic=message.topic,
                payload=dict(message.payload),
            )
            .on_conflict_do_update(
                index_elements=[OutboxMessage.id],
                set_={
                    "topic": message.topic,
                    "payload": dict(message.payload),
                    "status": "pending",
                    "available_at": func.now(),
                    "published_at": None,
                    "claim_token": None,
                    "claim_expires_at": None,
                    "last_error_code": None,
                },
            )
        )


def downgrade() -> None:
    # Replayed commands are safe and may already have completed by downgrade time.
    pass
