"""PostgreSQL coverage for the independent Worker verification execution path."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic import command
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from conftest import worker_migration_config
from ownlayer_contracts.infrastructure import (
    SERVER_VERIFY_RESULT_TOPIC,
    SERVER_VERIFY_V2_TOPIC,
    ServerVerificationCommand,
    ServerVerificationContext,
    ServerVerificationContextRequest,
    ServerVerificationObservations,
)
from shared.outbox.model import OutboxMessage
from worker.jobs.servers.contracts import (
    VerificationObservation,
    VerificationServer,
    VpsVerificationProvider,
    WorkerPrivateKey,
)
from worker.jobs.servers.verify import ServerVerificationContextReader, VerifyServerJob
from worker.persistence.server_verification import ServerVerificationExecutionRow
from worker.persistence.server_verification_execution import SQLAlchemyServerVerificationExecution

pytestmark = pytest.mark.postgres


class StaticVerificationContextReader(ServerVerificationContextReader):
    def __init__(self) -> None:
        pass

    async def get(self, request: ServerVerificationContextRequest) -> ServerVerificationContext:
        return ServerVerificationContext(
            server_id=uuid4(),
            organization_id=uuid4(),
            expected_server_version=request.expected_server_version,
            hostname="server.example.com",
            port=22,
            username="devops",
            host_key_fingerprint="SHA256:" + "A" * 43,
            private_key=SecretStr("fixture-private-key"),
        )


class StaticVerificationProvider(VpsVerificationProvider):
    async def verify(
        self, server: VerificationServer, private_key: WorkerPrivateKey
    ) -> VerificationObservation:
        assert server.hostname == "server.example.com"
        assert private_key.value == "fixture-private-key"
        return VerificationObservation(
            address="8.8.8.8",
            operating_system="Linux",
            distribution="debian",
            os_version="12",
            architecture="x86_64",
            cpu_count=4,
            memory_bytes=8_000_000_000,
            available_storage_bytes=16_000_000_000,
            docker_version="Docker version 27.0.0",
        )


def test_v2_worker_verification_persists_result_in_worker_database(postgres_engine):
    worker_schema: str | None = None
    database: AsyncEngine | None = None

    async def execute(database: AsyncEngine) -> None:
        sessions = async_sessionmaker(database, expire_on_commit=False)
        execution = SQLAlchemyServerVerificationExecution(sessions)
        operation_id = uuid4()
        deadline_at = datetime.now(UTC) + timedelta(minutes=5)
        assert await execution.accept(operation_id, 0, 3, deadline_at) is True
        assert await execution.recover_due() == 1
        async with sessions() as session:
            recovery_message = await session.scalar(
                select(OutboxMessage).where(
                    OutboxMessage.topic == SERVER_VERIFY_V2_TOPIC,
                    OutboxMessage.payload["operation_id"].as_string() == str(operation_id),
                )
            )
            assert recovery_message is not None
        handler = VerifyServerJob(
            execution,
            StaticVerificationContextReader(),
            StaticVerificationProvider(),
        )

        result = await handler.execute(
            ServerVerificationCommand(
                operation_id=operation_id,
                generation=0,
                expected_server_version=3,
                deadline_at=deadline_at,
            )
        )

        # The recovery scan inserted the same execution before delivery, so accepting
        # the delivered command is an idempotent duplicate while execution still proceeds.
        assert result.accepted is False
        assert result.outcome == "succeeded"
        async with sessions() as session:
            row = await session.scalar(
                select(ServerVerificationExecutionRow).where(
                    ServerVerificationExecutionRow.operation_id == operation_id
                )
            )
            assert row is not None
            assert row.status == "succeeded"
            messages = tuple(
                await session.scalars(
                    select(OutboxMessage)
                    .where(OutboxMessage.topic == SERVER_VERIFY_RESULT_TOPIC)
                    .order_by(OutboxMessage.created_at)
                )
            )
            assert [message.payload["outcome"] for message in messages] == [
                "running",
                "succeeded",
            ]
            assert isinstance(
                ServerVerificationObservations.model_validate(messages[-1].payload["observations"]),
                ServerVerificationObservations,
            )

    try:
        with postgres_engine.begin() as connection:
            original_schema = connection.scalar(text("SELECT current_schema()"))
            assert isinstance(original_schema, str)
            worker_schema = f"{original_schema}_verification"
            connection.execute(text(f'CREATE SCHEMA "{worker_schema}"'))
            connection.execute(text(f'SET LOCAL search_path TO "{worker_schema}"'))
            config = worker_migration_config(connection)
            command.upgrade(config, "head")

        database = create_async_engine(
            postgres_engine.url,
            connect_args={"options": f"-csearch_path={worker_schema}"},
            poolclass=NullPool,
            hide_parameters=True,
        )
        asyncio.run(execute(database))
    finally:
        if database is not None:
            asyncio.run(database.dispose())
        if worker_schema is not None:
            with postgres_engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{worker_schema}" CASCADE'))
