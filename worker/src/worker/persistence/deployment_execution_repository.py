"""Fenced Worker leases and bounded Backend result publication for deployments."""

import re
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ownlayer_contracts import ExecutionMessage
from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentResultMessage,
    DeploymentEndpointContext,
    DeploymentExecutionResultMessage,
    DeploymentRuntimeContext,
    application_deploy,
    customer_workflow_deployment_result,
    deployment_execution_result,
    workflow_application_deploy,
)
from shared.outbox.repository import enqueue_or_rearm_outbox_message, enqueue_outbox_message
from worker.jobs.deployments.execution_contracts import (
    DeploymentExecutionLease,
    WorkerDeploymentExecutionRepository,
)
from worker.persistence.deployment_execution import DeploymentExecutionRow

_CLAIM_DURATION = timedelta(seconds=45)
_MAX_ATTEMPTS = 3
_WORKFLOW_OBSERVATION_INTERVAL = timedelta(seconds=15)


class SQLAlchemyWorkerDeploymentExecutionRepository(WorkerDeploymentExecutionRepository):
    """Use Worker-owned state only; Backend remains authoritative for deployment state."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def claim(
        self, context: DeploymentRuntimeContext | CustomerWorkflowDeploymentContext
    ) -> DeploymentExecutionLease | None:
        workflow = isinstance(context, CustomerWorkflowDeploymentContext)
        operation = "workflow" if workflow else context.status
        environment_id = (
            None if workflow else cast(DeploymentRuntimeContext, context).environment_id
        )
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            await session.execute(
                insert(DeploymentExecutionRow)
                .values(
                    deployment_id=context.deployment_id,
                    generation=context.generation,
                    expected_version=context.version,
                    operation=operation,
                    project_id=context.project_id,
                    environment_id=environment_id,
                    status="pending",
                    attempt=0,
                    next_attempt_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        DeploymentExecutionRow.deployment_id,
                        DeploymentExecutionRow.generation,
                        DeploymentExecutionRow.expected_version,
                        DeploymentExecutionRow.operation,
                    ]
                )
            )
            row = await session.scalar(
                select(DeploymentExecutionRow)
                .where(
                    DeploymentExecutionRow.deployment_id == context.deployment_id,
                    DeploymentExecutionRow.generation == context.generation,
                    DeploymentExecutionRow.expected_version == context.version,
                    DeploymentExecutionRow.operation == operation,
                )
                .with_for_update(skip_locked=True)
            )
            if (
                row is None
                or row.project_id != context.project_id
                or row.environment_id != environment_id
                or row.status == "completed"
                or row.next_attempt_at > now
                or row.status == "running"
                and row.claim_expires_at is not None
                and row.claim_expires_at > now
            ):
                return None
            if workflow and row.provider_workflow_run_id is None:
                row.provider_workflow_run_id = await session.scalar(
                    select(DeploymentExecutionRow.provider_workflow_run_id)
                    .where(
                        DeploymentExecutionRow.deployment_id == context.deployment_id,
                        DeploymentExecutionRow.generation == context.generation,
                        DeploymentExecutionRow.operation == "workflow",
                        DeploymentExecutionRow.expected_version < context.version,
                        DeploymentExecutionRow.provider_workflow_run_id.is_not(None),
                    )
                    .order_by(DeploymentExecutionRow.expected_version.desc())
                    .limit(1)
                )
            if workflow:
                await session.execute(
                    update(DeploymentExecutionRow)
                    .where(
                        DeploymentExecutionRow.deployment_id == context.deployment_id,
                        DeploymentExecutionRow.generation == context.generation,
                        DeploymentExecutionRow.operation == "workflow",
                        DeploymentExecutionRow.expected_version < context.version,
                        DeploymentExecutionRow.status == "pending",
                    )
                    .values(status="completed", completed_at=now)
                )
            if row.status == "running" and row.attempt >= _MAX_ATTEMPTS:
                row.status = "completed"
                row.completed_at = now
                row.claim_token = None
                row.claim_expires_at = None
                message: ExecutionMessage
                if workflow:
                    workflow_result = CustomerWorkflowDeploymentResultMessage(
                        deployment_id=row.deployment_id,
                        project_id=row.project_id,
                        project_environment_id=cast(
                            CustomerWorkflowDeploymentContext, context
                        ).project_environment_id,
                        generation=row.generation,
                        expected_version=row.expected_version,
                        attempt=row.attempt,
                        status="failed",
                        observed_at=now,
                        failure_code="deployment_execution_recovery_exhausted",
                    )
                    message = customer_workflow_deployment_result(workflow_result)
                else:
                    container_result = DeploymentExecutionResultMessage(
                        deployment_id=row.deployment_id,
                        project_id=row.project_id,
                        environment_id=cast(UUID, row.environment_id),
                        generation=row.generation,
                        expected_version=row.expected_version,
                        attempt=row.attempt,
                        operation=cast(
                            Literal["deploying", "verifying", "deleting"], row.operation
                        ),
                        outcome="failed",
                        started_at=row.started_at or now,
                        completed_at=now,
                        failure_code="deployment_execution_recovery_exhausted",
                    )
                    message = deployment_execution_result(container_result)
                await enqueue_outbox_message(
                    session,
                    message.topic,
                    message.payload,
                    message_id=message.message_id,
                )
                return None
            row.status = "running"
            row.attempt += 1
            row.started_at = row.started_at or now
            row.claim_token = uuid4()
            row.claim_expires_at = now + _CLAIM_DURATION
            return DeploymentExecutionLease(
                deployment_id=row.deployment_id,
                project_id=row.project_id,
                environment_id=row.environment_id,
                generation=row.generation,
                expected_version=row.expected_version,
                operation=cast(
                    Literal["deploying", "verifying", "deleting", "workflow"], row.operation
                ),
                attempt=row.attempt,
                claim_token=row.claim_token,
                started_at=row.started_at,
                provider_workflow_run_id=row.provider_workflow_run_id,
            )

    async def heartbeat(self, lease: DeploymentExecutionLease) -> bool:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(DeploymentExecutionRow)
                .where(
                    DeploymentExecutionRow.deployment_id == lease.deployment_id,
                    DeploymentExecutionRow.generation == lease.generation,
                    DeploymentExecutionRow.expected_version == lease.expected_version,
                    DeploymentExecutionRow.operation == lease.operation,
                    DeploymentExecutionRow.status == "running",
                    DeploymentExecutionRow.attempt == lease.attempt,
                    DeploymentExecutionRow.claim_token == lease.claim_token,
                    DeploymentExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return False
            row.claim_expires_at = now + _CLAIM_DURATION
            return True

    async def finish_customer_workflow(
        self,
        lease: DeploymentExecutionLease,
        result: CustomerWorkflowDeploymentResultMessage,
        *,
        retryable: bool = False,
    ) -> bool:
        if lease.operation != "workflow" or (
            result.deployment_id,
            result.project_id,
            result.generation,
            result.expected_version,
            result.attempt,
        ) != (
            lease.deployment_id,
            lease.project_id,
            lease.generation,
            lease.expected_version,
            lease.attempt,
        ):
            return False
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(DeploymentExecutionRow)
                .where(
                    DeploymentExecutionRow.deployment_id == lease.deployment_id,
                    DeploymentExecutionRow.generation == lease.generation,
                    DeploymentExecutionRow.expected_version == lease.expected_version,
                    DeploymentExecutionRow.operation == "workflow",
                    DeploymentExecutionRow.project_id == lease.project_id,
                    DeploymentExecutionRow.status == "running",
                    DeploymentExecutionRow.attempt == lease.attempt,
                    DeploymentExecutionRow.claim_token == lease.claim_token,
                    DeploymentExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return False
            if retryable and row.attempt < _MAX_ATTEMPTS:
                retry_at = now + timedelta(seconds=min(5 * (2 ** (row.attempt - 1)), 300))
                row.status = "pending"
                row.next_attempt_at = retry_at
                row.claim_token = None
                row.claim_expires_at = None
                scheduled = workflow_application_deploy(
                    row.deployment_id, row.generation, version=row.expected_version
                )
                await enqueue_outbox_message(
                    session,
                    scheduled.topic,
                    scheduled.payload,
                    message_id=scheduled.message_id,
                    available_at=retry_at,
                )
                return True
            row.claim_token = None
            row.claim_expires_at = None
            row.provider_workflow_run_id = result.run_id or row.provider_workflow_run_id
            terminal = result.status in {"succeeded", "failed"}
            row.status = "completed" if terminal else "pending"
            row.completed_at = now if terminal else None
            if not terminal:
                row.attempt = 0
                retry_at = now + _WORKFLOW_OBSERVATION_INTERVAL
                row.next_attempt_at = retry_at
                scheduled = workflow_application_deploy(
                    row.deployment_id,
                    row.generation,
                    version=row.expected_version + 1,
                )
                await enqueue_outbox_message(
                    session,
                    scheduled.topic,
                    scheduled.payload,
                    message_id=scheduled.message_id,
                    available_at=retry_at,
                )
            message = customer_workflow_deployment_result(result)
            await enqueue_outbox_message(
                session, message.topic, message.payload, message_id=message.message_id
            )
            return True

    async def finish(
        self,
        lease: DeploymentExecutionLease,
        *,
        outcome: Literal["succeeded", "failed"],
        endpoint: DeploymentEndpointContext | None = None,
        healthy: bool | None = None,
        provider_absent: bool | None = None,
        failure_code: str | None = None,
        retryable: bool = False,
        log_content: str | None = None,
    ) -> bool:
        if lease.operation == "workflow":
            return False
        now = datetime.now(UTC)
        if failure_code is not None and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", failure_code) is None:
            failure_code = "deployment_provider_failure"
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(DeploymentExecutionRow)
                .where(
                    DeploymentExecutionRow.deployment_id == lease.deployment_id,
                    DeploymentExecutionRow.generation == lease.generation,
                    DeploymentExecutionRow.expected_version == lease.expected_version,
                    DeploymentExecutionRow.operation == lease.operation,
                    DeploymentExecutionRow.project_id == lease.project_id,
                    DeploymentExecutionRow.environment_id == lease.environment_id,
                    DeploymentExecutionRow.status == "running",
                    DeploymentExecutionRow.attempt == lease.attempt,
                    DeploymentExecutionRow.claim_token == lease.claim_token,
                    DeploymentExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return False
            if outcome == "failed" and retryable and row.attempt < _MAX_ATTEMPTS:
                retry_at = now + timedelta(seconds=min(5 * (2 ** (row.attempt - 1)), 300))
                row.status = "pending"
                row.next_attempt_at = retry_at
                row.claim_token = None
                row.claim_expires_at = None
                message = application_deploy(row.deployment_id, row.generation)
                await enqueue_outbox_message(
                    session,
                    message.topic,
                    message.payload,
                    message_id=message.message_id,
                    available_at=retry_at,
                )
                return True

            row.status = "completed"
            row.completed_at = now
            row.claim_token = None
            row.claim_expires_at = None
            result = DeploymentExecutionResultMessage(
                deployment_id=row.deployment_id,
                project_id=row.project_id,
                environment_id=cast(UUID, row.environment_id),
                generation=row.generation,
                expected_version=row.expected_version,
                attempt=row.attempt,
                operation=lease.operation,
                outcome=outcome,
                started_at=lease.started_at,
                completed_at=now,
                endpoint=endpoint if outcome == "succeeded" else None,
                healthy=healthy if outcome == "succeeded" else None,
                provider_absent=provider_absent if outcome == "succeeded" else None,
                failure_code=(
                    None
                    if outcome == "succeeded"
                    else failure_code or "deployment_provider_failure"
                ),
                log_content=log_content,
            )
            message = deployment_execution_result(result)
            await enqueue_outbox_message(
                session,
                message.topic,
                message.payload,
                message_id=message.message_id,
            )
            return True

    async def recover_due(self, *, cooldown_seconds: int, limit: int = 100) -> int:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            rows = list(
                (
                    await session.scalars(
                        select(DeploymentExecutionRow)
                        .where(
                            or_(
                                and_(
                                    DeploymentExecutionRow.status == "pending",
                                    DeploymentExecutionRow.next_attempt_at <= now,
                                ),
                                and_(
                                    DeploymentExecutionRow.status == "running",
                                    DeploymentExecutionRow.claim_expires_at <= now,
                                ),
                            )
                        )
                        .order_by(DeploymentExecutionRow.next_attempt_at)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            count = 0
            for row in rows:
                message = (
                    workflow_application_deploy(row.deployment_id, row.generation)
                    if row.operation == "workflow"
                    else application_deploy(row.deployment_id, row.generation)
                )
                count += int(
                    await enqueue_or_rearm_outbox_message(
                        session,
                        message.topic,
                        message.payload,
                        message.message_id,
                        now=now,
                        cooldown=timedelta(seconds=cooldown_seconds),
                    )
                )
            return count
