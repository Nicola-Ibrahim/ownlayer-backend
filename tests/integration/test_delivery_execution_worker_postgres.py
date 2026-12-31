"""Worker-owned delivery leases, workflow references, retries, and result outbox rows."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic import command
from conftest import migration_config
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    CUSTOMER_DEPLOYMENT_RESULT_TOPIC,
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentResultMessage,
    DeploymentEndpointContext,
)
from shared.outbox.model import OutboxMessage
from worker.persistence.deployment_execution import DeploymentExecutionRow
from worker.persistence.deployment_execution_repository import (
    SQLAlchemyWorkerDeploymentExecutionRepository,
)

pytestmark = pytest.mark.postgres


def _context(
    deployment_id,
    project_id,
    repository_id,
    build_id,
    environment_id,
    *,
    version: int,
    status: str,
) -> CustomerWorkflowDeploymentContext:
    return CustomerWorkflowDeploymentContext(
        deployment_id=deployment_id,
        project_id=project_id,
        repository_id=repository_id,
        build_id=build_id,
        project_environment_id=environment_id,
        generation=1,
        version=version,
        attempt=0,
        status=status,
        source_commit_sha="a" * 40,
        configuration_digest="b" * 64,
        image_digest="sha256:" + "c" * 64,
        service_name="api",
        external_workflow_run_id=None,
    )


def test_customer_deployment_worker_owns_requeue_and_workflow_reference(postgres_engine) -> None:
    schema: str | None = None
    async_engine = None
    deployment_id, project_id, repository_id, build_id, environment_id = (uuid4() for _ in range(5))

    async def verify_worker_database(database) -> None:
        sessions = async_sessionmaker(database, expire_on_commit=False)
        execution = SQLAlchemyWorkerDeploymentExecutionRepository(sessions)
        context = _context(
            deployment_id,
            project_id,
            repository_id,
            build_id,
            environment_id,
            version=0,
            status="requested",
        )
        first = await execution.claim(context)
        assert first is not None and first.attempt == 1
        assert await execution.claim(context) is None

        queued = CustomerWorkflowDeploymentResultMessage(
            deployment_id=deployment_id,
            project_id=project_id,
            project_environment_id=environment_id,
            generation=1,
            expected_version=0,
            attempt=first.attempt,
            status="queued",
            observed_at=datetime.now(UTC),
            run_id="98765",
        )
        assert await execution.finish_customer_workflow(first, queued)

        async with sessions() as session:
            first_row = await session.scalar(
                select(DeploymentExecutionRow).where(
                    DeploymentExecutionRow.deployment_id == deployment_id,
                    DeploymentExecutionRow.expected_version == 0,
                )
            )
            queued_task = await session.scalar(
                select(OutboxMessage).where(
                    OutboxMessage.topic == APPLICATION_DEPLOY_WORKFLOW_TOPIC,
                    OutboxMessage.payload["version"].as_integer() == 1,
                )
            )
            progress_result = await session.scalar(
                select(OutboxMessage).where(OutboxMessage.topic == CUSTOMER_DEPLOYMENT_RESULT_TOPIC)
            )
            assert first_row is not None
            assert first_row.status == "pending"
            assert first_row.provider_workflow_run_id == "98765"
            assert first_row.attempt == 0
            assert queued_task is not None
            assert progress_result is not None

        next_context = _context(
            deployment_id,
            project_id,
            repository_id,
            build_id,
            environment_id,
            version=1,
            status="deploying",
        )
        second = await execution.claim(next_context)
        assert second is not None
        assert second.provider_workflow_run_id == "98765"
        assert second.attempt == 1
        assert await execution.claim(next_context) is None

        async with sessions() as session, session.begin():
            await session.execute(
                update(DeploymentExecutionRow)
                .where(
                    DeploymentExecutionRow.deployment_id == deployment_id,
                    DeploymentExecutionRow.expected_version == 1,
                )
                .values(claim_expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert await execution.recover_due(cooldown_seconds=30) == 1
        recovered = await execution.claim(next_context)
        assert recovered is not None and recovered.attempt == 2
        assert recovered.provider_workflow_run_id == "98765"

        completed = CustomerWorkflowDeploymentResultMessage(
            deployment_id=deployment_id,
            project_id=project_id,
            project_environment_id=environment_id,
            generation=1,
            expected_version=1,
            attempt=recovered.attempt,
            status="succeeded",
            observed_at=datetime.now(UTC),
            run_id="98765",
            endpoint=DeploymentEndpointContext(
                url="https://api.example.test", routing_reference="deployment-1"
            ),
        )
        assert await execution.finish_customer_workflow(recovered, completed)
        async with sessions() as session:
            second_row = await session.scalar(
                select(DeploymentExecutionRow).where(
                    DeploymentExecutionRow.deployment_id == deployment_id,
                    DeploymentExecutionRow.expected_version == 1,
                )
            )
            assert second_row is not None and second_row.status == "completed"
            assert second_row.provider_workflow_run_id == "98765"

    try:
        with postgres_engine.begin() as connection:
            original_schema = connection.scalar(text("SELECT current_schema()"))
            assert isinstance(original_schema, str)
            schema = f"{original_schema}_delivery_execution"
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            command.upgrade(migration_config(connection), "head")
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
