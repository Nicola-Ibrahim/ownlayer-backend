"""Short transaction adapters for customer infrastructure execution."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.messages import HubMessage
from hub.domain.infrastructure.server import CustomerVps
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationOperation,
    ServerConfigurationStatus,
)
from hub.domain.infrastructure.server_verification import (
    ServerVerificationOperation,
    ServerVerificationStatus,
)
from hub.domain.infrastructure.terraform_run import TerraformRun, TerraformRunStatus
from hub.domain.infrastructure.terraform_stack import TerraformStack
from hub.infra.persistence.database_time import database_now
from hub.infra.persistence.models.infrastructure import (
    ServerConfigurationOperationRow,
    ServerVerificationOperationRow,
    TerraformRunRow,
)
from hub.infra.persistence.repositories.infrastructure.aws_connection import (
    SQLAlchemyAwsCustomerConnectionRepository,
)
from hub.infra.persistence.repositories.infrastructure.servers import (
    SQLAlchemyCustomerVpsRepository,
    SQLAlchemyServerConfigurationRepository,
    SQLAlchemyServerVerificationRepository,
)
from hub.infra.persistence.repositories.infrastructure.terraform import (
    SQLAlchemyTerraformRunRepository,
    SQLAlchemyTerraformStackRepository,
)
from shared.outbox.repository import enqueue_outbox_message
from worker.jobs.servers.contracts import (
    ServerConfigurationCandidate,
    ServerConfigurationExecution,
    ServerVerificationCandidate,
    ServerVerificationExecution,
)
from worker.jobs.terraform.contracts import (
    TerraformExecution,
    TerraformExecutionCandidate,
)


class SQLAlchemyServerConfigurationExecution(ServerConfigurationExecution):
    """Lock, compare and persist configuration transitions in short transactions."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def current_time(self) -> datetime:
        async with self._sessions() as session:
            return await database_now(session, clock="wall")

    async def load(self, operation_id: UUID) -> ServerConfigurationCandidate | None:
        async with self._sessions() as session, session.begin():
            configurations = SQLAlchemyServerConfigurationRepository(session)
            operation = await configurations.get_for_update(operation_id)
            if operation is None:
                return None
            record = await SQLAlchemyCustomerVpsRepository(session).get_for_update(
                organization_id=operation.organization_id,
                server_id=operation.server_id,
            )
            return ServerConfigurationCandidate(
                operation=operation,
                observed_at=await database_now(session, clock="wall"),
                server=None if record is None else record[0],
                credential_ciphertext=None if record is None else record[1],
                credential_key_id=None if record is None else record[2],
            )

    async def persist(
        self,
        *,
        expected: ServerConfigurationOperation,
        operation: ServerConfigurationOperation,
        expected_server_version: int | None = None,
        message: HubMessage | None = None,
        available_at: datetime | None = None,
    ) -> bool:
        async with self._sessions() as session, session.begin():
            configurations = SQLAlchemyServerConfigurationRepository(session)
            if await configurations.get_for_update(expected.id) != expected:
                return False
            if expected_server_version is not None:
                record = await SQLAlchemyCustomerVpsRepository(session).get_for_update(
                    organization_id=expected.organization_id,
                    server_id=expected.server_id,
                )
                if record is None or record[0].version != expected_server_version:
                    return False
            await configurations.save(operation)
            if message is not None:
                _outbox_message = message
                await enqueue_outbox_message(
                    session,
                    _outbox_message.topic,
                    _outbox_message.payload(),
                    message_id=_outbox_message.message_id,
                    available_at=available_at,
                )
            return True

    async def recoverable_ids(self, *, now: datetime, limit: int) -> tuple[UUID, ...]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ServerConfigurationOperationRow.id)
                .where(
                    ServerConfigurationOperationRow.status.in_(
                        (
                            ServerConfigurationStatus.PENDING.value,
                            ServerConfigurationStatus.RUNNING.value,
                        )
                    ),
                    or_(
                        (
                            (ServerConfigurationOperationRow.status == "pending")
                            & (ServerConfigurationOperationRow.next_attempt_at <= now)
                        ),
                        (
                            (ServerConfigurationOperationRow.status == "running")
                            & (ServerConfigurationOperationRow.claim_expires_at <= now)
                        ),
                        ServerConfigurationOperationRow.deadline_at <= now,
                    ),
                )
                .order_by(ServerConfigurationOperationRow.created_at)
                .limit(limit)
            )
            return tuple(rows.all())


class SQLAlchemyServerVerificationExecution(ServerVerificationExecution):
    """Lock, compare and persist execution transitions in independent transactions."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def current_time(self) -> datetime:
        async with self._sessions() as session:
            return await database_now(session, clock="wall")

    async def load(self, operation_id: UUID) -> ServerVerificationCandidate | None:
        async with self._sessions() as session, session.begin():
            operations = SQLAlchemyServerVerificationRepository(session)
            operation = await operations.get_for_update(operation_id)
            if operation is None:
                return None
            servers = SQLAlchemyCustomerVpsRepository(session)
            record = await servers.get_for_update(
                organization_id=operation.organization_id,
                server_id=operation.server_id,
            )
            return ServerVerificationCandidate(
                operation=operation,
                observed_at=await database_now(session, clock="wall"),
                server=None if record is None else record[0],
                credential_ciphertext=None if record is None else record[1],
                credential_key_id=None if record is None else record[2],
            )

    async def persist(
        self,
        *,
        expected: ServerVerificationOperation,
        operation: ServerVerificationOperation,
        expected_server_version: int | None = None,
        server: CustomerVps | None = None,
        message: HubMessage | None = None,
        available_at: datetime | None = None,
    ) -> bool:
        async with self._sessions() as session, session.begin():
            operations = SQLAlchemyServerVerificationRepository(session)
            current = await operations.get_for_update(expected.id)
            if current != expected:
                return False
            if expected_server_version is not None or server is not None:
                if expected_server_version is None:
                    raise ValueError("Server verification transition requires an expected version")
                servers = SQLAlchemyCustomerVpsRepository(session)
                record = await servers.get_for_update(
                    organization_id=expected.organization_id,
                    server_id=expected.server_id,
                )
                if record is None or record[0].version != expected_server_version:
                    return False
                if server is not None and not await servers.save(
                    server,
                    expected_version=expected_server_version,
                ):
                    return False
            await operations.save(operation)
            if message is not None:
                _outbox_message = message
                await enqueue_outbox_message(
                    session,
                    _outbox_message.topic,
                    _outbox_message.payload(),
                    message_id=_outbox_message.message_id,
                    available_at=available_at,
                )
            return True

    async def recoverable_ids(self, *, now: datetime, limit: int) -> tuple[UUID, ...]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ServerVerificationOperationRow.id)
                .where(
                    ServerVerificationOperationRow.status.in_(
                        (
                            ServerVerificationStatus.PENDING.value,
                            ServerVerificationStatus.RUNNING.value,
                        )
                    ),
                    or_(
                        (
                            (ServerVerificationOperationRow.status == "pending")
                            & (ServerVerificationOperationRow.next_attempt_at <= now)
                        ),
                        (
                            (ServerVerificationOperationRow.status == "running")
                            & (ServerVerificationOperationRow.claim_expires_at <= now)
                        ),
                        ServerVerificationOperationRow.deadline_at <= now,
                    ),
                )
                .order_by(ServerVerificationOperationRow.created_at)
                .limit(limit)
            )
            return tuple(rows.all())


class SQLAlchemyTerraformExecution(TerraformExecution):
    """Lock stack, connection and run in a stable order and persist atomically."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def current_time(self) -> datetime:
        async with self._sessions() as session:
            value = await session.scalar(select(func.clock_timestamp()))
            assert isinstance(value, datetime)
            return value.astimezone(UTC)

    async def load(self, run_id: UUID) -> TerraformExecutionCandidate | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(select(TerraformRunRow).where(TerraformRunRow.id == run_id))
            if row is None:
                return None
            stacks = SQLAlchemyTerraformStackRepository(session)
            stack = await stacks.get_for_update(
                organization_id=row.organization_id,
                stack_id=row.stack_id,
            )
            if stack is None:
                return None
            connection = await SQLAlchemyAwsCustomerConnectionRepository(session).get_for_update(
                organization_id=row.organization_id,
                connection_id=stack.connection_id,
            )
            run = await SQLAlchemyTerraformRunRepository(session).get_for_update(run_id)
            if (
                run is None
                or run.organization_id != row.organization_id
                or run.stack_id != stack.id
            ):
                return None
            return TerraformExecutionCandidate(
                run=run,
                stack=stack,
                connection=connection,
                observed_at=await database_now(session, clock="wall"),
            )

    async def persist(
        self,
        *,
        expected: TerraformRun,
        run: TerraformRun,
        expected_stack_version: int,
        expected_connection_version: int | None = None,
        stack: TerraformStack | None = None,
        message: HubMessage | None = None,
        available_at: datetime | None = None,
    ) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(TerraformRunRow).where(TerraformRunRow.id == expected.id)
            )
            if row is None:
                return False
            stacks = SQLAlchemyTerraformStackRepository(session)
            current_stack = await stacks.get_for_update(
                organization_id=row.organization_id,
                stack_id=row.stack_id,
            )
            if current_stack is None or current_stack.version != expected_stack_version:
                return False
            connection = await SQLAlchemyAwsCustomerConnectionRepository(session).get_for_update(
                organization_id=row.organization_id,
                connection_id=current_stack.connection_id,
            )
            if expected_connection_version is not None and (
                connection is None or connection.version != expected_connection_version
            ):
                return False
            runs = SQLAlchemyTerraformRunRepository(session)
            current_run = await runs.get_for_update(expected.id)
            if current_run != expected:
                return False
            if stack is not None and not await stacks.save(
                stack,
                expected_version=expected_stack_version,
            ):
                return False
            await runs.save(run)
            if message is not None:
                _outbox_message = message
                await enqueue_outbox_message(
                    session,
                    _outbox_message.topic,
                    _outbox_message.payload(),
                    message_id=_outbox_message.message_id,
                    available_at=available_at,
                )
            return True

    async def recoverable_ids(self, *, now: datetime, limit: int) -> tuple[UUID, ...]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(TerraformRunRow.id)
                .where(
                    TerraformRunRow.status.in_(
                        (
                            TerraformRunStatus.PENDING.value,
                            TerraformRunStatus.RUNNING.value,
                            TerraformRunStatus.PLANNED.value,
                            TerraformRunStatus.APPROVED.value,
                            TerraformRunStatus.APPLYING.value,
                        )
                    ),
                    or_(
                        TerraformRunRow.status.in_(
                            (
                                TerraformRunStatus.PENDING.value,
                                TerraformRunStatus.APPROVED.value,
                            )
                        ),
                        TerraformRunRow.claim_expires_at <= now,
                        TerraformRunRow.deadline_at <= now,
                    ),
                )
                .order_by(TerraformRunRow.created_at)
                .limit(limit)
            )
            return tuple(rows.all())
