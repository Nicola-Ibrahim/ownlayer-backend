"""Copy Worker-owned rows into the canonical Backend database migration history."""

import os

from alembic import context, op

from migrations.metadata import registered_metadata
from migrations.worker_cutover import copy_worker_database

revision = "20270101_worker_cutover"
down_revision = "20261231_delivery_worker_state"
branch_labels = None
depends_on = None


def _setting(attribute: str, environment: str) -> object:
    value = context.get_context().config.attributes.get(attribute)
    return os.environ.get(environment) if value is None else value


def upgrade() -> None:
    mode = _setting("worker_database_cutover_mode", "WORKER_DATABASE_CUTOVER_MODE")
    if mode == "empty":
        return
    if mode != "copy":
        raise RuntimeError(
            "Set WORKER_DATABASE_CUTOVER_MODE to 'copy' or explicitly confirm 'empty'"
        )

    quiesced = _setting("worker_database_cutover_quiesced", "WORKER_DATABASE_CUTOVER_QUIESCED")
    if quiesced is not True and str(quiesced).casefold() != "true":
        raise RuntimeError(
            "Stop Worker processes and set WORKER_DATABASE_CUTOVER_QUIESCED=true before copying"
        )
    source_url = _setting("worker_database_cutover_url", "WORKER_DATABASE_CUTOVER_URL")
    if not isinstance(source_url, str) or not source_url:
        raise RuntimeError("WORKER_DATABASE_CUTOVER_URL is required in copy mode")
    source_schema = _setting("worker_database_cutover_schema", "WORKER_DATABASE_CUTOVER_SCHEMA")
    if source_schema is None:
        source_schema = "public"
    if not isinstance(source_schema, str):
        raise RuntimeError("WORKER_DATABASE_CUTOVER_SCHEMA must be a string")

    copy_worker_database(
        op.get_bind(),
        source_url=source_url,
        source_schema=source_schema,
        metadata=registered_metadata(),
    )


def downgrade() -> None:
    # This revision only copies data. Keeping the destination rows is safer than an inverse copy.
    pass
