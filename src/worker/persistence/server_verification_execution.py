"""Atomic Worker-side verification claims and result outbox writes."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ownlayer_contracts.infrastructure import (
    SERVER_VERIFY_RESULT_TOPIC,
    verify_customer_server_v2,
)
from shared.outbox.model import OutboxMessage
from shared.outbox.repository import enqueue_or_rearm_outbox_message
from worker.jobs.servers.contracts import ServerVerificationExecution, VerificationExecution
from worker.persistence.server_verification import ServerVerificationExecutionRow


class SQLAlchemyServerVerificationExecution(ServerVerificationExecution):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def accept(
        self,
        operation_id: UUID,
        generation: int,
        expected_server_version: int,
        deadline_at: datetime,
    ) -> bool | None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            result = await session.execute(
                insert(ServerVerificationExecutionRow)
                .values(
                    operation_id=operation_id,
                    generation=generation,
                    expected_server_version=expected_server_version,
                    attempts=0,
                    next_attempt_at=now,
                    deadline_at=deadline_at,
                    status="pending",
                )
                .on_conflict_do_nothing(index_elements=["operation_id", "generation"])
                .returning(ServerVerificationExecutionRow.operation_id)
            )
            if result.scalar_one_or_none() is not None:
                return True
            existing = await session.scalar(
                select(ServerVerificationExecutionRow).where(
                    ServerVerificationExecutionRow.operation_id == operation_id,
                    ServerVerificationExecutionRow.generation == generation,
                )
            )
            if (
                existing is None
                or existing.expected_server_version != expected_server_version
                or existing.deadline_at != deadline_at
            ):
                return None
            return False

    async def claim(self, operation_id: UUID, generation: int) -> VerificationExecution | None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ServerVerificationExecutionRow)
                .where(
                    ServerVerificationExecutionRow.operation_id == operation_id,
                    ServerVerificationExecutionRow.generation == generation,
                )
                .with_for_update()
            )
            if row is None or row.status in {"succeeded", "failed", "cancelled"}:
                return None
            if (
                row.status == "running"
                and row.claim_expires_at is not None
                and row.claim_expires_at > now
            ):
                return None
            if row.deadline_at <= now or row.attempts >= 3:
                row.status = "failed"
                row.outcome = "failed"
                row.error_code = (
                    "deadline_expired" if row.deadline_at <= now else "attempts_exhausted"
                )
                row.claim_token = None
                row.claim_expires_at = None
                self._enqueue_result(session, row, "failed", now, error_code=row.error_code)
                return None
            if row.next_attempt_at > now:
                return None
            row.status = "running"
            row.attempts += 1
            row.claim_token = uuid4()
            row.claim_expires_at = now + timedelta(seconds=60)
            self._enqueue_result(session, row, "running", now)
            return VerificationExecution(
                operation_id=row.operation_id,
                generation=row.generation,
                expected_server_version=row.expected_server_version,
                attempts=row.attempts,
                status=row.status,
                next_attempt_at=row.next_attempt_at,
                deadline_at=row.deadline_at,
                claim_token=row.claim_token,
                claim_expires_at=row.claim_expires_at,
            )

    async def finish(
        self,
        execution: VerificationExecution,
        *,
        outcome: str,
        error_code: str | None = None,
        observations: dict[str, object] | None = None,
    ) -> bool:
        now = datetime.now(UTC)
        if execution.claim_token is None:
            return False
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ServerVerificationExecutionRow)
                .where(
                    ServerVerificationExecutionRow.operation_id == execution.operation_id,
                    ServerVerificationExecutionRow.generation == execution.generation,
                    ServerVerificationExecutionRow.status == "running",
                    ServerVerificationExecutionRow.claim_token == execution.claim_token,
                    ServerVerificationExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if (
                row is None
                or row.status != "running"
                or row.claim_token != execution.claim_token
                or row.claim_expires_at is None
                or row.claim_expires_at <= now
            ):
                return False
            delay = min(30 * row.attempts, 120)
            retry_at = now + timedelta(seconds=delay)
            if outcome == "retry_scheduled" and row.attempts < 3 and retry_at < row.deadline_at:
                row.status = "pending"
                row.error_code = error_code
                row.next_attempt_at = retry_at
            else:
                final_outcome = "failed" if outcome == "retry_scheduled" else outcome
                row.status = final_outcome
                row.outcome = final_outcome
                row.error_code = error_code
                row.observations = observations
                outcome = final_outcome
            row.claim_token = None
            row.claim_expires_at = None
            self._enqueue_result(
                session,
                row,
                outcome,
                now,
                error_code=row.error_code,
                observations=observations,
            )
            return True

    async def recover_due(self, *, limit: int = 100) -> int:
        if limit < 1:
            raise ValueError("Recovery limit must be positive")
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            rows = list(
                (
                    await session.scalars(
                        select(ServerVerificationExecutionRow)
                        .where(
                            (ServerVerificationExecutionRow.status == "pending")
                            & (
                                (ServerVerificationExecutionRow.next_attempt_at <= now)
                                | (ServerVerificationExecutionRow.deadline_at <= now)
                                | (ServerVerificationExecutionRow.attempts >= 3)
                            )
                            | (
                                (ServerVerificationExecutionRow.status == "running")
                                & (
                                    (ServerVerificationExecutionRow.claim_expires_at <= now)
                                    | ServerVerificationExecutionRow.claim_expires_at.is_(None)
                                )
                            )
                        )
                        .order_by(ServerVerificationExecutionRow.next_attempt_at)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            recovered = 0
            for row in rows:
                message = verify_customer_server_v2(
                    row.operation_id,
                    row.generation,
                    row.expected_server_version,
                    row.deadline_at,
                )
                recovered += int(
                    await enqueue_or_rearm_outbox_message(
                        session,
                        message.topic,
                        message.payload,
                        message.message_id,
                        now=now,
                        cooldown=timedelta(minutes=5),
                    )
                )
            return recovered

    @staticmethod
    def _enqueue_result(
        session: AsyncSession,
        row: ServerVerificationExecutionRow,
        outcome: str,
        now: datetime,
        *,
        error_code: str | None = None,
        observations: dict[str, object] | None = None,
    ) -> None:
        session.add(
            OutboxMessage(
                id=uuid4(),
                topic=SERVER_VERIFY_RESULT_TOPIC,
                payload={
                    "operation_id": str(row.operation_id),
                    "generation": row.generation,
                    "expected_server_version": row.expected_server_version,
                    "outcome": outcome,
                    "attempt": row.attempts,
                    "error_code": error_code,
                    "observations": observations,
                    "occurred_at": now.isoformat(),
                },
                available_at=now,
            )
        )
