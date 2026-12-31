"""Alembic environment for the isolated Worker database."""

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlalchemy.engine import make_url

from worker.persistence.base import WorkerBase
from worker.persistence.deployment_execution import DeploymentExecutionRow
from worker.persistence.image_build_execution import ImageBuildExecutionRow
from worker.persistence.resource_execution_models import ResourceExecutionRow
from worker.persistence.server_configuration import ServerConfigurationExecutionRow
from worker.persistence.server_verification import ServerVerificationExecutionRow
from worker.persistence.terraform_execution import TerraformExecutionRow

_ = (
    ImageBuildExecutionRow,
    DeploymentExecutionRow,
    ServerVerificationExecutionRow,
    ServerConfigurationExecutionRow,
    TerraformExecutionRow,
    ResourceExecutionRow,
)

config = context.config
target_metadata = WorkerBase.metadata


def _url() -> str:
    import os

    value = os.environ.get("WORKER_DATABASE_URL")
    if not value:
        raise RuntimeError("WORKER_DATABASE_URL is required for Worker migrations")
    if not value.startswith("postgresql+psycopg://"):
        raise RuntimeError("Worker database URL must use postgresql+psycopg")
    return value


def run_migrations_offline() -> None:
    context.configure(
        url=make_url(_url()),
        target_metadata=target_metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied_connection = config.attributes.get("connection")
    if supplied_connection is not None:
        context.configure(
            connection=supplied_connection,
            target_metadata=target_metadata,
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _url()
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


run_migrations_offline() if context.is_offline_mode() else run_migrations_online()
