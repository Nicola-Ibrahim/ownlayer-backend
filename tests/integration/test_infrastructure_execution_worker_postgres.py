"""Durable Worker-owned server configuration and Terraform execution records."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic import command
from conftest import worker_migration_config
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_RESULT_TOPIC,
    SERVER_CONFIGURE_TOPIC,
    TERRAFORM_RESULT_TOPIC,
    ServerConfigurationCommand,
    TerraformExecutionCommand,
)
from shared.outbox.model import OutboxMessage
from worker.persistence.infrastructure_execution import (
    SQLAlchemyServerConfigurationExecution,
    SQLAlchemyTerraformExecution,
)
from worker.persistence.server_configuration import ServerConfigurationExecutionRow
from worker.persistence.terraform_execution import TerraformExecutionRow

pytestmark = pytest.mark.postgres


def test_worker_owned_configuration_and_terraform_claims_survive_restart(postgres_engine) -> None:
    schema: str | None = None
    async_engine = None

    async def verify_worker_database(database) -> None:
        sessions = async_sessionmaker(database, expire_on_commit=False)
        configuration = SQLAlchemyServerConfigurationExecution(sessions)
        terraform = SQLAlchemyTerraformExecution(sessions)
        deadline = datetime.now(UTC) + timedelta(hours=2)
        config_command = ServerConfigurationCommand(
            operation_id=uuid4(),
            generation=2,
            expected_server_version=7,
            deadline_at=deadline,
        )
        terraform_command = TerraformExecutionCommand(
            run_id=uuid4(),
            generation=5,
            stage="plan",
            stack_revision=3,
            expected_stack_version=8,
            deadline_at=deadline,
        )

        assert await configuration.accept(config_command) is True
        assert await configuration.accept(config_command) is False
        first_claim = await configuration.claim(config_command)
        assert first_claim is not None
        async with sessions() as session, session.begin():
            await session.execute(
                update(ServerConfigurationExecutionRow)
                .where(ServerConfigurationExecutionRow.operation_id == config_command.operation_id)
                .values(claim_expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert await configuration.finish(first_claim, outcome="succeeded") is False
        assert await configuration.recover_due() == 1
        async with sessions() as session:
            dispatched = await session.scalar(
                select(OutboxMessage).where(
                    OutboxMessage.topic == SERVER_CONFIGURE_TOPIC,
                    OutboxMessage.payload["operation_id"].as_string()
                    == str(config_command.operation_id),
                )
            )
            assert dispatched is not None
            claim = await configuration.claim(config_command)
        assert claim is not None and claim.attempt == 2
        assert await configuration.finish(claim, outcome="succeeded") is True

        assert await terraform.accept(terraform_command, connection_version=11) is True
        terraform_claim = await terraform.claim(terraform_command)
        assert terraform_claim is not None
        assert (
            await terraform.finish(
                terraform_claim,
                outcome="succeeded",
                result={
                    "plan_digest": "a" * 64,
                    "plan_storage_key": "unit/terraform.tfplan",
                    "plan_summary": ("create aws_vpc.customer",),
                },
            )
            is True
        )

        async with sessions() as session:
            config_row = await session.scalar(
                select(ServerConfigurationExecutionRow).where(
                    ServerConfigurationExecutionRow.operation_id == config_command.operation_id
                )
            )
            terraform_row = await session.scalar(
                select(TerraformExecutionRow).where(
                    TerraformExecutionRow.run_id == terraform_command.run_id
                )
            )
            config_result = await session.scalar(
                select(OutboxMessage).where(OutboxMessage.topic == SERVER_CONFIGURE_RESULT_TOPIC)
            )
            terraform_result = await session.scalar(
                select(OutboxMessage).where(OutboxMessage.topic == TERRAFORM_RESULT_TOPIC)
            )
            assert config_row is not None and config_row.status == "succeeded"
            assert terraform_row is not None and terraform_row.status == "succeeded"
            assert config_result is not None and config_result.payload["attempt"] == 2
            assert terraform_result is not None
            assert terraform_result.payload["connection_version"] == 11
            assert terraform_result.payload["plan_digest"] == "a" * 64

    try:
        with postgres_engine.begin() as connection:
            original_schema = connection.scalar(text("SELECT current_schema()"))
            assert isinstance(original_schema, str)
            schema = f"{original_schema}_infra_execution"
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            config = worker_migration_config(connection)
            command.upgrade(config, "head")
        async_engine = create_async_engine(
            postgres_engine.url,
            connect_args={"options": f"-csearch_path={schema}"},
            poolclass=NullPool,
            hide_parameters=True,
        )
        asyncio.run(verify_worker_database(async_engine))
    finally:
        if async_engine is not None:
            asyncio.run(async_engine.dispose())
        if schema is not None:
            with postgres_engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
