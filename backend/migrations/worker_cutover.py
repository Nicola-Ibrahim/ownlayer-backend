"""Copy the retired Worker database into the canonical Backend database."""

import re
from collections.abc import Mapping

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import MetaData

_WORKER_TABLES = (
    "outbox_messages",
    "worker_image_build_executions",
    "worker_deployment_executions",
    "worker_resource_executions",
    "server_configuration_executions",
    "server_verification_executions",
    "terraform_executions",
)
_WORKER_MIGRATION_HEAD = "20261231_04"
_BATCH_SIZE = 500


def copy_worker_database(
    target: Connection,
    *,
    source_url: str,
    source_schema: str,
    metadata: MetaData,
) -> Mapping[str, int]:
    """Copy every Worker execution and outbox row without modifying the source."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", source_schema) is None:
        raise ValueError("Worker cutover source schema is invalid")
    url = make_url(source_url)
    if url.drivername != "postgresql+psycopg":
        raise ValueError("Worker cutover source must use postgresql+psycopg")

    source_engine = sa.create_engine(url, hide_parameters=True, poolclass=NullPool)
    copied: dict[str, int] = {}
    try:
        with source_engine.connect() as source:
            quoted_schema = source.dialect.identifier_preparer.quote(source_schema)
            source.execute(sa.text(f"SET search_path TO {quoted_schema}"))
            target_identity = target.execute(
                sa.text("SELECT current_database(), current_schema()")
            ).one()
            source_identity = source.execute(
                sa.text("SELECT current_database(), current_schema()")
            ).one()
            if source_identity == target_identity:
                raise RuntimeError("Worker cutover source and target resolve to the same schema")

            revisions = tuple(source.scalars(sa.text("SELECT version_num FROM alembic_version")))
            if revisions != (_WORKER_MIGRATION_HEAD,):
                raise RuntimeError(
                    "Worker cutover source must be upgraded to its supported migration head"
                )

            source_metadata = MetaData()
            for name in _WORKER_TABLES:
                target_table = metadata.tables.get(name)
                if target_table is None:
                    raise RuntimeError(f"Canonical migration metadata is missing {name}")
                source_table = sa.Table(name, source_metadata, autoload_with=source)
                source_columns = {column.name for column in source_table.columns}
                target_columns = {column.name for column in target_table.columns}
                source_primary_key = tuple(
                    column.name for column in source_table.primary_key.columns
                )
                primary_keys = tuple(column.name for column in target_table.primary_key.columns)
                if source_columns != target_columns or source_primary_key != primary_keys:
                    raise RuntimeError(f"Worker cutover source schema differs for {name}")
                updates = tuple(
                    column.name
                    for column in target_table.columns
                    if column.name not in primary_keys
                )
                copied[name] = 0
                statement = sa.select(source_table)
                result = source.execution_options(stream_results=True).execute(statement)
                while batch := result.mappings().fetchmany(_BATCH_SIZE):
                    rows = [dict(row) for row in batch]
                    if name == "outbox_messages":
                        source_by_id = {row["id"]: row for row in rows}
                        existing = target.execute(
                            sa.select(
                                target_table.c.id,
                                target_table.c.topic,
                                target_table.c.payload,
                            ).where(target_table.c.id.in_(source_by_id))
                        ).mappings()
                        for current in existing:
                            incoming = source_by_id[current["id"]]
                            if (
                                current["topic"] != incoming["topic"]
                                or current["payload"] != incoming["payload"]
                            ):
                                raise RuntimeError(
                                    "Worker cutover found an outbox message ID collision"
                                )
                    publication = insert(target_table).values(rows)
                    publication = publication.on_conflict_do_update(
                        index_elements=[target_table.c[key] for key in primary_keys],
                        set_={key: getattr(publication.excluded, key) for key in updates},
                    ).returning(*[target_table.c[key] for key in primary_keys])
                    applied = target.execute(publication).fetchall()
                    copied[name] += len(applied)
                result.close()
    finally:
        source_engine.dispose()
    return copied
