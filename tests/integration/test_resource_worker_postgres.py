"""PostgreSQL durability checks for Worker-owned resource execution records."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_foundation_postgres import async_engine_for

from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_RESULT_TOPIC,
    RESOURCE_OPERATION_TOPIC,
    DatabaseExecutionSpecification,
    ResourceExecutionContext,
    ResourceProviderEndpointMessage,
)
from shared.outbox.model import OutboxMessage
from worker.persistence.base import WorkerBase
from worker.persistence.resource_execution import SQLAlchemyWorkerResourceExecutionRepository
from worker.persistence.resource_execution_models import ResourceExecutionRow

pytestmark = pytest.mark.postgres


def execution_context(*, action: str = "provision") -> ResourceExecutionContext:
    return ResourceExecutionContext(
        operation_id=uuid4(),
        resource_id=uuid4(),
        installation_id=uuid4(),
        generation=1,
        attempt=0,
        next_attempt_at=datetime.now(UTC),
        deadline_at=datetime.now(UTC) + timedelta(minutes=10),
        action=action,
        target_id="local",
        specification=DatabaseExecutionSpecification(
            kind="database",
            template_id="postgres",
            version="16",
            target_id="local",
            size_id="small",
            cpu_millis=500,
            memory_bytes=1024**3,
            storage_bytes=8 * 1024**3,
        ),
        database_user="u_0123456789abcdefabcd" if action != "delete" else None,
        database_name="db_0123456789abcdefabcd" if action != "delete" else None,
        database_password="application-password" if action != "delete" else None,
        database_administrator_password="administrator-password" if action != "delete" else None,
    )


async def worker_database(postgres_engine):
    engine = async_engine_for(postgres_engine)
    async with engine.begin() as connection:
        await connection.run_sync(WorkerBase.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def test_execution_acceptance_claim_and_result_are_durable_and_fenced(postgres_engine) -> None:
    async def exercise() -> None:
        engine, sessions = await worker_database(postgres_engine)
        try:
            context = execution_context()
            repository = SQLAlchemyWorkerResourceExecutionRepository(sessions)
            assert await repository.accept(context) is True
            assert await repository.accept(context) is False
            claim = await repository.claim(context.operation_id)
            assert claim is not None
            assert claim.attempt == 1
            assert await repository.claim(context.operation_id) is None
            assert await repository.heartbeat(claim) is True
            assert (
                await repository.finish(
                    claim,
                    outcome="succeeded",
                    endpoint=ResourceProviderEndpointMessage(
                        host="db.example.test", port=5432, provider_id="provider-123"
                    ),
                )
                is True
            )
            async with sessions() as session:
                row = await session.get(ResourceExecutionRow, context.operation_id)
                assert row is not None and row.status == "succeeded"
                result = await session.scalar(
                    select(OutboxMessage).where(
                        OutboxMessage.topic == RESOURCE_OPERATION_RESULT_TOPIC
                    )
                )
                assert result is not None
                assert result.payload.keys() == {"result"}
                assert "application-password" not in str(result.payload)
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_migrated_attempt_can_be_reclaimed_and_completed(postgres_engine) -> None:
    async def exercise() -> None:
        engine, sessions = await worker_database(postgres_engine)
        try:
            context = execution_context().model_copy(update={"attempt": 3})
            repository = SQLAlchemyWorkerResourceExecutionRepository(sessions)
            assert await repository.accept(context) is True
            claim = await repository.claim(context.operation_id)
            assert claim is not None
            assert claim.attempt == 4
            assert (
                await repository.finish(
                    claim,
                    outcome="succeeded",
                    endpoint=ResourceProviderEndpointMessage(
                        host="db.example.test", port=5432, provider_id="provider-123"
                    ),
                )
                is True
            )
            async with sessions() as session:
                row = await session.get(ResourceExecutionRow, context.operation_id)
                assert row is not None and row.status == "succeeded" and row.attempt == 4
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_backend_requeued_operation_rearms_terminal_worker_record(postgres_engine) -> None:
    async def exercise() -> None:
        engine, sessions = await worker_database(postgres_engine)
        try:
            context = execution_context(action="delete")
            repository = SQLAlchemyWorkerResourceExecutionRepository(sessions)
            assert await repository.accept(context) is True
            claim = await repository.claim(context.operation_id)
            assert claim is not None
            assert (
                await repository.finish(
                    claim,
                    outcome="succeeded",
                    provider_absent=True,
                )
                is True
            )
            assert await repository.accept(context) is False

            retry_context = context.model_copy(
                update={
                    "attempt": claim.attempt,
                    "next_attempt_at": datetime.now(UTC) + timedelta(seconds=1),
                    "deadline_at": datetime.now(UTC) + timedelta(days=1),
                }
            )
            assert await repository.accept(retry_context) is True
            retry_claim = await repository.claim(context.operation_id)
            assert retry_claim is not None
            assert retry_claim.attempt == claim.attempt + 1
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_expired_worker_claim_cannot_record_a_provider_success(postgres_engine) -> None:
    async def exercise() -> None:
        engine, sessions = await worker_database(postgres_engine)
        try:
            context = execution_context()
            repository = SQLAlchemyWorkerResourceExecutionRepository(sessions)
            assert await repository.accept(context) is True
            claim = await repository.claim(context.operation_id)
            assert claim is not None
            async with sessions() as session, session.begin():
                row = await session.get(ResourceExecutionRow, context.operation_id)
                assert row is not None
                row.claim_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            assert await repository.finish(claim, outcome="succeeded") is False
            async with sessions() as session:
                row = await session.get(ResourceExecutionRow, context.operation_id)
                assert row is not None and row.status == "running"
                result = await session.scalar(
                    select(OutboxMessage).where(
                        OutboxMessage.topic == RESOURCE_OPERATION_RESULT_TOPIC
                    )
                )
                assert result is None
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_provider_retry_and_result_outbox_are_worker_owned(postgres_engine) -> None:
    async def exercise() -> None:
        engine, sessions = await worker_database(postgres_engine)
        try:
            context = execution_context(action="delete")
            repository = SQLAlchemyWorkerResourceExecutionRepository(sessions)
            assert await repository.accept(context) is True
            claim = await repository.claim(context.operation_id)
            assert claim is not None
            assert (
                await repository.finish(
                    claim,
                    outcome="uncertain",
                    error_code="provider_unavailable",
                    provider_absent=False,
                )
                is True
            )
            async with sessions() as session:
                row = await session.get(ResourceExecutionRow, context.operation_id)
                assert row is not None and row.status == "pending"
                retry = await session.scalar(
                    select(OutboxMessage).where(OutboxMessage.topic == RESOURCE_OPERATION_TOPIC)
                )
                assert retry is not None
                assert retry.available_at > datetime.now(UTC)
                result = await session.scalar(
                    select(OutboxMessage).where(
                        OutboxMessage.topic == RESOURCE_OPERATION_RESULT_TOPIC
                    )
                )
                assert result is None
        finally:
            await engine.dispose()

    asyncio.run(exercise())
