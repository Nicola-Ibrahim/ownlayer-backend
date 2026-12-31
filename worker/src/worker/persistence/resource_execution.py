"""Worker-owned resource claims and durable result publication."""

import re
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_RESULT_TOPIC,
    DatabaseExecutionSpecification,
    ResourceExecutionContext,
    ResourceExecutionResultMessage,
    ResourceProviderEndpointMessage,
    VirtualMachineExecutionSpecification,
    resource_operation,
    resource_operation_result,
)
from shared.outbox.repository import enqueue_or_rearm_outbox_message, enqueue_outbox_message
from worker.jobs.resources.contracts import ResourceExecutionLease
from worker.persistence.resource_execution_models import ResourceExecutionRow


class SQLAlchemyWorkerResourceExecutionRepository:
    """Persist provider claims and safe outcomes without accessing Backend tables."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def accept(self, context: ResourceExecutionContext) -> bool | None:
        specification = context.specification.model_dump(mode="json")
        async with self._sessions() as session, session.begin():
            result = await session.execute(
                insert(ResourceExecutionRow)
                .values(
                    operation_id=context.operation_id,
                    resource_id=context.resource_id,
                    installation_id=context.installation_id,
                    generation=context.generation,
                    action=context.action,
                    target_id=context.target_id,
                    specification=specification,
                    provider_id=context.provider_id,
                    # Backend attempts include executions completed before this
                    # Worker-owned record existed (for example during migration).
                    attempt=context.attempt,
                    status="pending",
                    backend_next_attempt_at=context.next_attempt_at,
                    next_attempt_at=datetime.now(UTC),
                    deadline_at=context.deadline_at,
                )
                .on_conflict_do_nothing(index_elements=[ResourceExecutionRow.operation_id])
                .returning(ResourceExecutionRow.operation_id)
            )
            if result.scalar_one_or_none() is not None:
                return True
            existing = await session.scalar(
                select(ResourceExecutionRow).where(
                    ResourceExecutionRow.operation_id == context.operation_id
                )
            )
            if (
                existing is None
                or existing.resource_id != context.resource_id
                or existing.installation_id != context.installation_id
                or existing.generation != context.generation
                or existing.action != context.action
                or existing.target_id != context.target_id
                or existing.specification != specification
            ):
                return None
            if existing.status in {"succeeded", "failed"}:
                # Backend may requeue the same deletion or reconciliation intent.
                # A terminal Worker row must then represent the new accepted cycle.
                if context.next_attempt_at <= existing.backend_next_attempt_at:
                    return False
                existing.attempt = context.attempt
                existing.status = "pending"
                existing.backend_next_attempt_at = context.next_attempt_at
                existing.next_attempt_at = datetime.now(UTC)
                existing.deadline_at = context.deadline_at
                existing.claim_token = None
                existing.claim_expires_at = None
                existing.error_code = None
                existing.provider_endpoint = None
                existing.provider_absent = None
                existing.completed_at = None
                return True
            if existing.deadline_at != context.deadline_at:
                return None
            return False

    async def claim(self, operation_id: UUID) -> ResourceExecutionLease | None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ResourceExecutionRow)
                .where(ResourceExecutionRow.operation_id == operation_id)
                .with_for_update()
            )
            if row is None or row.status in {"succeeded", "failed"}:
                return None
            if row.status == "running" and row.claim_expires_at is not None:
                if row.claim_expires_at > now:
                    return None
            if row.next_attempt_at > now or row.deadline_at <= now:
                return None
            row.status = "running"
            row.attempt += 1
            row.claim_token = uuid4()
            row.claim_expires_at = now + timedelta(seconds=60)
            return ResourceExecutionLease(
                operation_id=row.operation_id,
                resource_id=row.resource_id,
                installation_id=row.installation_id,
                generation=row.generation,
                action=cast(Literal["provision", "delete", "reconcile"], row.action),
                target_id=row.target_id,
                specification=(
                    DatabaseExecutionSpecification.model_validate(row.specification, strict=True)
                    if row.specification.get("kind") == "database"
                    else VirtualMachineExecutionSpecification.model_validate(
                        row.specification, strict=True
                    )
                ),
                provider_id=row.provider_id,
                attempt=row.attempt,
                claim_token=row.claim_token,
                deadline_at=row.deadline_at,
            )

    async def finish(
        self,
        execution: ResourceExecutionLease,
        *,
        outcome: Literal["succeeded", "failed", "uncertain"],
        error_code: str | None = None,
        endpoint: ResourceProviderEndpointMessage | None = None,
        provider_absent: bool | None = None,
        outstanding_provider_operations: bool = False,
    ) -> bool:
        now = datetime.now(UTC)
        safe_error_code = (
            error_code
            if error_code is not None and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", error_code)
            else "provider_failure"
        )
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ResourceExecutionRow)
                .where(
                    ResourceExecutionRow.operation_id == execution.operation_id,
                    ResourceExecutionRow.generation == execution.generation,
                    ResourceExecutionRow.status == "running",
                    ResourceExecutionRow.claim_token == execution.claim_token,
                    ResourceExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return False
            retry_at = now + timedelta(seconds=min(30 * row.attempt, 120))
            if outcome != "succeeded" and row.attempt < 3 and retry_at < row.deadline_at:
                row.status = "pending"
                row.next_attempt_at = retry_at
                row.error_code = safe_error_code
                row.claim_token = None
                row.claim_expires_at = None
                message = resource_operation(row.operation_id, row.attempt)
                await enqueue_outbox_message(
                    session,
                    message.topic,
                    message.payload,
                    message_id=message.message_id,
                    available_at=retry_at,
                )
                return True

            result_outcome = "succeeded" if outcome == "succeeded" else outcome
            row.status = result_outcome if result_outcome == "succeeded" else "failed"
            row.error_code = None if result_outcome == "succeeded" else safe_error_code
            row.provider_endpoint = None if endpoint is None else endpoint.model_dump(mode="json")
            row.provider_absent = provider_absent
            row.completed_at = now
            row.claim_token = None
            row.claim_expires_at = None
            result = ResourceExecutionResultMessage(
                operation_id=row.operation_id,
                resource_id=row.resource_id,
                generation=row.generation,
                action=cast(Literal["provision", "delete", "reconcile"], row.action),
                outcome=result_outcome,
                attempt=row.attempt,
                endpoint=endpoint,
                provider_absent=provider_absent,
                outstanding_provider_operations=outstanding_provider_operations,
                error_code=None if result_outcome == "succeeded" else safe_error_code,
                occurred_at=now,
            )
            message = resource_operation_result(result)
            await enqueue_outbox_message(
                session,
                RESOURCE_OPERATION_RESULT_TOPIC,
                message.payload,
                message_id=message.message_id,
            )
            return True

    async def heartbeat(self, execution: ResourceExecutionLease) -> bool:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ResourceExecutionRow)
                .where(
                    ResourceExecutionRow.operation_id == execution.operation_id,
                    ResourceExecutionRow.generation == execution.generation,
                    ResourceExecutionRow.status == "running",
                    ResourceExecutionRow.claim_token == execution.claim_token,
                    ResourceExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return False
            row.claim_expires_at = now + timedelta(seconds=60)
            return True

    async def recover_due(self, *, limit: int = 100) -> int:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            rows = list(
                (
                    await session.scalars(
                        select(ResourceExecutionRow)
                        .where(
                            or_(
                                and_(
                                    ResourceExecutionRow.status == "pending",
                                    ResourceExecutionRow.next_attempt_at <= now,
                                ),
                                and_(
                                    ResourceExecutionRow.status == "running",
                                    ResourceExecutionRow.claim_expires_at <= now,
                                ),
                            )
                        )
                        .order_by(ResourceExecutionRow.next_attempt_at)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            rearmed = 0
            for row in rows:
                message = resource_operation(row.operation_id, row.attempt)
                rearmed += int(
                    await enqueue_or_rearm_outbox_message(
                        session,
                        message.topic,
                        message.payload,
                        message.message_id,
                        now=now,
                        cooldown=timedelta(minutes=5),
                    )
                )
            return rearmed
