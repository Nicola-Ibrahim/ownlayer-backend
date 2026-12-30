"""Worker-owned atomic execution claims, retry state, and result outbox writes."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_RESULT_TOPIC,
    TERRAFORM_RESULT_TOPIC,
    ServerConfigurationCommand,
    ServerConfigurationResultMessage,
    TerraformExecutionCommand,
    TerraformExecutionResultMessage,
    apply_customer_terraform,
    configure_customer_server,
    plan_customer_terraform,
)
from shared.outbox.model import OutboxMessage
from shared.outbox.repository import enqueue_or_rearm_outbox_message
from worker.jobs.servers.contracts import InfrastructureClaim, ServerConfigurationExecution
from worker.jobs.terraform.contracts import (
    TERRAFORM_CLAIM_DURATION_SECONDS,
    TerraformExecution,
)
from worker.persistence.server_configuration import ServerConfigurationExecutionRow
from worker.persistence.terraform_execution import TerraformExecutionRow

_CONFIGURATION_CLAIM_DURATION = timedelta(minutes=35)
_TERRAFORM_CLAIM_DURATION = timedelta(seconds=TERRAFORM_CLAIM_DURATION_SECONDS)
_CONFIGURATION_MAX_ATTEMPTS = 3
_TERRAFORM_MAX_ATTEMPTS = 5


class SQLAlchemyServerConfigurationExecution(ServerConfigurationExecution):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def accept(self, command: ServerConfigurationCommand) -> bool | None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            inserted = await session.scalar(
                insert(ServerConfigurationExecutionRow)
                .values(
                    operation_id=command.operation_id,
                    generation=command.generation,
                    expected_server_version=command.expected_server_version,
                    attempts=0,
                    next_attempt_at=now,
                    deadline_at=command.deadline_at,
                    status="pending",
                )
                .on_conflict_do_nothing(index_elements=["operation_id", "generation"])
                .returning(ServerConfigurationExecutionRow.operation_id)
            )
            if inserted is not None:
                return True
            row = await session.scalar(
                select(ServerConfigurationExecutionRow).where(
                    ServerConfigurationExecutionRow.operation_id == command.operation_id,
                    ServerConfigurationExecutionRow.generation == command.generation,
                )
            )
            if row is None:
                return None
            if (
                row.expected_server_version != command.expected_server_version
                or row.deadline_at != command.deadline_at
            ):
                return None
            return False

    async def claim(self, command: ServerConfigurationCommand) -> InfrastructureClaim | None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ServerConfigurationExecutionRow)
                .where(
                    ServerConfigurationExecutionRow.operation_id == command.operation_id,
                    ServerConfigurationExecutionRow.generation == command.generation,
                )
                .with_for_update()
            )
            if row is None or row.status in {"succeeded", "failed", "cancelled"}:
                return None
            if row.status == "running" and row.claim_expires_at is not None:
                if row.claim_expires_at > now:
                    return None
            if row.deadline_at <= now or row.attempts >= _CONFIGURATION_MAX_ATTEMPTS:
                row.status = "failed"
                row.claim_token = None
                row.claim_expires_at = None
                error_code = "deadline_expired" if row.deadline_at <= now else "attempts_exhausted"
                row.outcome = {"outcome": "failed", "error_code": error_code}
                self._enqueue_result(
                    session,
                    row,
                    outcome="failed",
                    error_code=error_code,
                    now=now,
                )
                return None
            if row.next_attempt_at > now:
                return None
            row.attempts += 1
            row.status = "running"
            row.claim_token = uuid4()
            row.claim_expires_at = now + _CONFIGURATION_CLAIM_DURATION
            return InfrastructureClaim(
                operation_id=row.operation_id,
                generation=row.generation,
                expected_version=row.expected_server_version,
                attempt=row.attempts,
                stage="configure",
                deadline_at=row.deadline_at,
                claim_token=row.claim_token,
                claim_expires_at=row.claim_expires_at,
            )

    async def finish(
        self,
        claim: InfrastructureClaim,
        *,
        outcome: str,
        error_code: str | None = None,
    ) -> bool:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ServerConfigurationExecutionRow)
                .where(
                    ServerConfigurationExecutionRow.operation_id == claim.operation_id,
                    ServerConfigurationExecutionRow.generation == claim.generation,
                    ServerConfigurationExecutionRow.status == "running",
                    ServerConfigurationExecutionRow.claim_token == claim.claim_token,
                    ServerConfigurationExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None or row.claim_expires_at is None or row.claim_expires_at <= now:
                return False
            if outcome == "retry_scheduled":
                retry_at = now + timedelta(seconds=min(30 * row.attempts, 120))
                if row.attempts < _CONFIGURATION_MAX_ATTEMPTS and retry_at < row.deadline_at:
                    row.status = "pending"
                    row.outcome = {"outcome": outcome, "error_code": error_code}
                    row.next_attempt_at = retry_at
                    row.claim_token = None
                    row.claim_expires_at = None
                    self._enqueue_result(
                        session,
                        row,
                        outcome=outcome,
                        error_code=error_code,
                        now=now,
                    )
                    return True
                outcome = "failed"
                error_code = error_code or "attempts_exhausted"
            row.status = outcome
            row.outcome = {"outcome": outcome, "error_code": error_code}
            row.claim_token = None
            row.claim_expires_at = None
            self._enqueue_result(
                session,
                row,
                outcome=outcome,
                error_code=error_code,
                now=now,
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
                        select(ServerConfigurationExecutionRow)
                        .where(
                            ServerConfigurationExecutionRow.status.in_(("pending", "running")),
                            or_(
                                (ServerConfigurationExecutionRow.status == "pending")
                                & (ServerConfigurationExecutionRow.next_attempt_at <= now),
                                (ServerConfigurationExecutionRow.status == "running")
                                & (ServerConfigurationExecutionRow.claim_expires_at <= now),
                                ServerConfigurationExecutionRow.deadline_at <= now,
                            ),
                        )
                        .order_by(ServerConfigurationExecutionRow.next_attempt_at)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            recovered = 0
            for row in rows:
                message = configure_customer_server(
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
        row: ServerConfigurationExecutionRow,
        *,
        outcome: str,
        error_code: str | None,
        now: datetime,
    ) -> None:
        message = ServerConfigurationResultMessage(
            operation_id=row.operation_id,
            generation=row.generation,
            expected_server_version=row.expected_server_version,
            attempt=row.attempts,
            outcome=outcome,
            error_code=error_code,
            occurred_at=now,
        )
        session.add(
            OutboxMessage(
                id=uuid4(),
                topic=SERVER_CONFIGURE_RESULT_TOPIC,
                payload=message.model_dump(mode="json"),
                available_at=now,
            )
        )


class SQLAlchemyTerraformExecution(TerraformExecution):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def accept(
        self, command: TerraformExecutionCommand, connection_version: int
    ) -> bool | None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            inserted = await session.scalar(
                insert(TerraformExecutionRow)
                .values(
                    run_id=command.run_id,
                    generation=command.generation,
                    stage=command.stage,
                    stack_revision=command.stack_revision,
                    stack_version=command.expected_stack_version,
                    connection_version=connection_version,
                    attempts=0,
                    next_attempt_at=now,
                    deadline_at=command.deadline_at,
                    status="pending",
                )
                .on_conflict_do_nothing(index_elements=["run_id", "generation", "stage"])
                .returning(TerraformExecutionRow.run_id)
            )
            if inserted is not None:
                return True
            row = await session.scalar(
                select(TerraformExecutionRow).where(
                    TerraformExecutionRow.run_id == command.run_id,
                    TerraformExecutionRow.generation == command.generation,
                    TerraformExecutionRow.stage == command.stage,
                )
            )
            if row is None:
                return None
            if (
                row.stack_revision != command.stack_revision
                or row.stack_version != command.expected_stack_version
                or row.connection_version != connection_version
                or row.deadline_at != command.deadline_at
            ):
                return None
            return False

    async def claim(self, command: TerraformExecutionCommand) -> InfrastructureClaim | None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(TerraformExecutionRow)
                .where(
                    TerraformExecutionRow.run_id == command.run_id,
                    TerraformExecutionRow.generation == command.generation,
                    TerraformExecutionRow.stage == command.stage,
                )
                .with_for_update()
            )
            if row is None or row.status in {"succeeded", "failed", "cancelled"}:
                return None
            if row.status == "running" and row.claim_expires_at is not None:
                if row.claim_expires_at > now:
                    return None
            if row.deadline_at <= now or row.attempts >= _TERRAFORM_MAX_ATTEMPTS:
                row.status = "failed"
                row.claim_token = None
                row.claim_expires_at = None
                error_code = "deadline_expired" if row.deadline_at <= now else "attempts_exhausted"
                row.outcome = {"outcome": "failed", "error_code": error_code}
                self._enqueue_result(
                    session,
                    row,
                    outcome="failed",
                    result=None,
                    error_code=error_code,
                    now=now,
                )
                return None
            if row.next_attempt_at > now:
                return None
            row.attempts += 1
            row.status = "running"
            row.claim_token = uuid4()
            row.claim_expires_at = now + _TERRAFORM_CLAIM_DURATION
            return InfrastructureClaim(
                operation_id=row.run_id,
                generation=row.generation,
                expected_version=row.connection_version,
                attempt=row.attempts,
                stage=row.stage,
                deadline_at=row.deadline_at,
                claim_token=row.claim_token,
                claim_expires_at=row.claim_expires_at,
            )

    async def finish(
        self,
        claim: InfrastructureClaim,
        *,
        outcome: str,
        result: dict[str, object] | None = None,
        error_code: str | None = None,
    ) -> bool:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(TerraformExecutionRow)
                .where(
                    TerraformExecutionRow.run_id == claim.operation_id,
                    TerraformExecutionRow.generation == claim.generation,
                    TerraformExecutionRow.stage == claim.stage,
                    TerraformExecutionRow.status == "running",
                    TerraformExecutionRow.claim_token == claim.claim_token,
                    TerraformExecutionRow.claim_expires_at > now,
                )
                .with_for_update()
            )
            if row is None or row.claim_expires_at is None or row.claim_expires_at <= now:
                return False
            row.status = outcome
            row.outcome = {"outcome": outcome, "result": result, "error_code": error_code}
            row.claim_token = None
            row.claim_expires_at = None
            self._enqueue_result(
                session,
                row,
                outcome=outcome,
                result=result,
                error_code=error_code,
                now=now,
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
                        select(TerraformExecutionRow)
                        .where(
                            TerraformExecutionRow.status.in_(("pending", "running")),
                            or_(
                                (TerraformExecutionRow.status == "pending")
                                & (TerraformExecutionRow.next_attempt_at <= now),
                                (TerraformExecutionRow.status == "running")
                                & (TerraformExecutionRow.claim_expires_at <= now),
                                TerraformExecutionRow.deadline_at <= now,
                            ),
                        )
                        .order_by(TerraformExecutionRow.next_attempt_at)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            recovered = 0
            for row in rows:
                message = (
                    plan_customer_terraform(
                        row.run_id,
                        row.generation,
                        row.stack_revision,
                        row.stack_version,
                        row.deadline_at,
                    )
                    if row.stage == "plan"
                    else apply_customer_terraform(
                        row.run_id,
                        row.generation,
                        row.stack_revision,
                        row.stack_version,
                        row.deadline_at,
                    )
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
        row: TerraformExecutionRow,
        *,
        outcome: str,
        result: dict[str, object] | None,
        error_code: str | None,
        now: datetime,
    ) -> None:
        payload = dict(result or {})
        message = TerraformExecutionResultMessage.model_validate(
            {
                "run_id": row.run_id,
                "generation": row.generation,
                "stage": row.stage,
                "stack_revision": row.stack_revision,
                "stack_version": row.stack_version,
                "connection_version": row.connection_version,
                "attempt": row.attempts,
                "outcome": outcome,
                "error_code": error_code,
                "plan_digest": payload.get("plan_digest"),
                "plan_storage_key": payload.get("plan_storage_key"),
                "plan_summary": payload.get("plan_summary"),
                "outputs": payload.get("outputs"),
                "occurred_at": now,
            }
        )
        session.add(
            OutboxMessage(
                id=uuid4(),
                topic=TERRAFORM_RESULT_TOPIC,
                payload=message.model_dump(mode="json"),
                available_at=now,
            )
        )
