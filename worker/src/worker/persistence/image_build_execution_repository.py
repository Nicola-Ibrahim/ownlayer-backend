"""Durable Worker claims and bounded Backend result publication for image builds."""

import re
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ownlayer_contracts.delivery import (
    ImageBuildExecutionContext,
    ImageBuildExecutionResultMessage,
    cancel_workflow_image_build,
    image_build_execution_result,
    image_build_retry,
    workflow_image_build,
)
from shared.outbox.repository import enqueue_or_rearm_outbox_message, enqueue_outbox_message
from worker.jobs.builds.execution_contracts import (
    ImageBuildExecutionLease,
    WorkerImageBuildExecutionRepository,
)
from worker.persistence.image_build_execution import ImageBuildExecutionRow

_CLAIM_DURATION = timedelta(seconds=45)
_MAX_ATTEMPTS = 3


class SQLAlchemyWorkerImageBuildExecutionRepository(WorkerImageBuildExecutionRepository):
    """Use Worker-owned state only; Backend remains authoritative for build business state."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def accept(self, context: ImageBuildExecutionContext) -> bool | None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            inserted = await session.execute(
                insert(ImageBuildExecutionRow)
                .values(
                    build_id=context.build_id,
                    project_id=context.project_id,
                    generation=context.generation,
                    expected_version=context.version,
                    execution_strategy=context.execution_strategy,
                    attempt=context.attempt,
                    status="pending",
                    next_attempt_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        ImageBuildExecutionRow.build_id,
                        ImageBuildExecutionRow.generation,
                    ]
                )
                .returning(ImageBuildExecutionRow.build_id)
            )
            if inserted.scalar_one_or_none() is not None:
                return True
            row = await session.scalar(
                select(ImageBuildExecutionRow)
                .where(
                    ImageBuildExecutionRow.build_id == context.build_id,
                    ImageBuildExecutionRow.generation == context.generation,
                )
                .with_for_update()
            )
            if (
                row is None
                or row.project_id != context.project_id
                or row.expected_version != context.version
                or row.execution_strategy != context.execution_strategy
            ):
                return None
            return row.status in {"pending", "running"}

    async def claim(
        self,
        *,
        build_id: UUID,
        generation: int,
        attempt: int | None,
        execution_strategy: Literal["hub_managed", "customer_github_actions"],
    ) -> ImageBuildExecutionLease | None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ImageBuildExecutionRow)
                .where(
                    ImageBuildExecutionRow.build_id == build_id,
                    ImageBuildExecutionRow.generation == generation,
                )
                .with_for_update(skip_locked=True)
            )
            if row is None or row.status in {"succeeded", "failed"}:
                return None
            if row.execution_strategy != execution_strategy:
                return None
            if attempt is not None and attempt != row.attempt + 1:
                return None
            if row.status == "running" and row.claim_expires_at is not None:
                if row.claim_expires_at > now:
                    return None
            if row.next_attempt_at > now:
                return None
            row.status = "running"
            row.attempt += 1
            started_at = row.started_at or now
            row.started_at = started_at
            row.claim_token = uuid4()
            row.claim_expires_at = now + _CLAIM_DURATION
            row.failure_code = None
            return ImageBuildExecutionLease(
                build_id=row.build_id,
                project_id=row.project_id,
                generation=row.generation,
                expected_version=row.expected_version,
                attempt=row.attempt,
                execution_strategy=row.execution_strategy,
                workflow_run_id=row.workflow_run_id,
                workflow_dispatch_started=row.workflow_dispatch_started,
                claim_token=row.claim_token,
                started_at=started_at,
            )

    async def heartbeat(self, lease: ImageBuildExecutionLease) -> bool:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ImageBuildExecutionRow)
                .where(
                    ImageBuildExecutionRow.build_id == lease.build_id,
                    ImageBuildExecutionRow.generation == lease.generation,
                    ImageBuildExecutionRow.status == "running",
                    ImageBuildExecutionRow.claim_token == lease.claim_token,
                    ImageBuildExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return False
            row.claim_expires_at = now + _CLAIM_DURATION
            return True

    async def defer_customer_observation(
        self,
        lease: ImageBuildExecutionLease,
        *,
        workflow_run_id: str | None,
        dispatch_started: bool,
        available_at: datetime,
        cancellation_requested: bool = False,
    ) -> bool:
        now = datetime.now(UTC)
        if (
            lease.execution_strategy != "customer_github_actions"
            or available_at.tzinfo is None
            or available_at.utcoffset() is None
        ):
            return False
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ImageBuildExecutionRow)
                .where(
                    ImageBuildExecutionRow.build_id == lease.build_id,
                    ImageBuildExecutionRow.generation == lease.generation,
                    ImageBuildExecutionRow.expected_version == lease.expected_version,
                    ImageBuildExecutionRow.execution_strategy == lease.execution_strategy,
                    ImageBuildExecutionRow.status == "running",
                    ImageBuildExecutionRow.attempt == lease.attempt,
                    ImageBuildExecutionRow.claim_token == lease.claim_token,
                    ImageBuildExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return False
            if (
                workflow_run_id is not None
                and re.fullmatch(r"[0-9]{1,20}", workflow_run_id) is None
            ):
                return False
            if row.workflow_run_id is not None and workflow_run_id not in {
                None,
                row.workflow_run_id,
            }:
                return False
            row.workflow_run_id = row.workflow_run_id or workflow_run_id
            row.workflow_dispatch_started = row.workflow_dispatch_started or dispatch_started
            row.cancellation_requested = row.cancellation_requested or cancellation_requested
            row.status = "pending"
            row.next_attempt_at = available_at
            row.claim_token = None
            row.claim_expires_at = None
            message = (
                cancel_workflow_image_build(row.build_id, row.generation)
                if row.cancellation_requested
                else workflow_image_build(
                    row.build_id,
                    row.generation,
                    attempt=row.attempt + 1,
                )
            )
            await enqueue_outbox_message(
                session,
                message.topic,
                message.payload,
                message_id=message.message_id,
                available_at=available_at,
            )
            return True

    async def finish(
        self,
        lease: ImageBuildExecutionLease,
        *,
        outcome: str,
        image_registry: str | None = None,
        image_repository: str | None = None,
        image_digest: str | None = None,
        external_workflow_run_id: str | None = None,
        failure_code: str | None = None,
        retryable: bool = False,
        build_log: str | None = None,
    ) -> bool:
        if outcome not in {"succeeded", "failed"}:
            raise ValueError("Build execution outcome is invalid")
        if failure_code is not None and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", failure_code) is None:
            failure_code = "build_provider_failure"
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ImageBuildExecutionRow)
                .where(
                    ImageBuildExecutionRow.build_id == lease.build_id,
                    ImageBuildExecutionRow.generation == lease.generation,
                    ImageBuildExecutionRow.expected_version == lease.expected_version,
                    ImageBuildExecutionRow.execution_strategy == lease.execution_strategy,
                    ImageBuildExecutionRow.status == "running",
                    ImageBuildExecutionRow.attempt == lease.attempt,
                    ImageBuildExecutionRow.claim_token == lease.claim_token,
                    ImageBuildExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return False
            if external_workflow_run_id is not None and (
                lease.execution_strategy != "customer_github_actions"
                or re.fullmatch(r"[0-9]{1,20}", external_workflow_run_id) is None
                or row.workflow_run_id not in {None, external_workflow_run_id}
            ):
                return False
            if outcome == "failed" and retryable and row.attempt < _MAX_ATTEMPTS:
                retry_at = now + timedelta(seconds=min(5 * (2 ** (row.attempt - 1)), 300))
                row.status = "pending"
                row.failure_code = failure_code or "build_provider_failure"
                row.next_attempt_at = retry_at
                row.claim_token = None
                row.claim_expires_at = None
                if lease.execution_strategy == "hub_managed":
                    message = image_build_retry(row.build_id, row.generation, row.attempt + 1)
                elif row.cancellation_requested:
                    message = cancel_workflow_image_build(row.build_id, row.generation)
                else:
                    message = workflow_image_build(
                        row.build_id,
                        row.generation,
                        attempt=row.attempt + 1,
                    )
                await enqueue_outbox_message(
                    session,
                    message.topic,
                    message.payload,
                    message_id=message.message_id,
                    available_at=retry_at,
                )
                return True

            row.status = cast(Literal["succeeded", "failed"], outcome)
            row.workflow_run_id = row.workflow_run_id or external_workflow_run_id
            row.failure_code = (
                None if outcome == "succeeded" else failure_code or "build_provider_failure"
            )
            row.completed_at = now
            row.claim_token = None
            row.claim_expires_at = None
            result = ImageBuildExecutionResultMessage(
                build_id=row.build_id,
                project_id=row.project_id,
                generation=row.generation,
                expected_version=row.expected_version,
                attempt=row.attempt,
                external_workflow_run_id=external_workflow_run_id or row.workflow_run_id,
                outcome=cast(Literal["succeeded", "failed"], outcome),
                started_at=lease.started_at,
                completed_at=now,
                image_registry=image_registry if outcome == "succeeded" else None,
                image_repository=image_repository if outcome == "succeeded" else None,
                image_digest=image_digest if outcome == "succeeded" else None,
                failure_code=row.failure_code,
                build_log=build_log,
            )
            message = image_build_execution_result(result)
            await enqueue_outbox_message(
                session,
                message.topic,
                message.payload,
                message_id=message.message_id,
            )
            return True

    async def recover_due(self, *, cooldown: timedelta, limit: int = 100) -> int:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            rows = list(
                (
                    await session.scalars(
                        select(ImageBuildExecutionRow)
                        .where(
                            or_(
                                and_(
                                    ImageBuildExecutionRow.status == "pending",
                                    ImageBuildExecutionRow.next_attempt_at <= now,
                                ),
                                and_(
                                    ImageBuildExecutionRow.status == "running",
                                    ImageBuildExecutionRow.claim_expires_at <= now,
                                ),
                            )
                        )
                        .order_by(ImageBuildExecutionRow.next_attempt_at)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            rearmed = 0
            for row in rows:
                if row.execution_strategy == "hub_managed":
                    message = image_build_retry(row.build_id, row.generation, row.attempt + 1)
                elif row.cancellation_requested:
                    message = cancel_workflow_image_build(row.build_id, row.generation)
                else:
                    message = workflow_image_build(
                        row.build_id,
                        row.generation,
                        attempt=row.attempt + 1,
                    )
                rearmed += int(
                    await enqueue_or_rearm_outbox_message(
                        session,
                        message.topic,
                        message.payload,
                        message.message_id,
                        now=now,
                        cooldown=cooldown,
                    )
                )
            return rearmed
