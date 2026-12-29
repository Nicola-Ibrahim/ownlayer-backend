"""Short transaction adapters for customer infrastructure execution."""

from dataclasses import asdict
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.infrastructure.aws_connection import AwsConnectionStatus, AwsCustomerConnection
from hub.domain.infrastructure.server import (
    CustomerServerStatus,
    CustomerVps,
    VpsInspection,
)
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationOperation,
    ServerConfigurationStatus,
)
from hub.domain.infrastructure.server_verification import (
    ServerVerificationOperation,
    ServerVerificationStatus,
)
from hub.domain.infrastructure.terraform_run import TerraformRun, TerraformRunStatus
from hub.domain.infrastructure.terraform_stack import (
    AwsVpsStackConfiguration,
    TerraformStack,
    TerraformStackStatus,
)
from shared.contracts.hub import HubMessage
from shared.db.database_time import database_now
from shared.infra.persistence.hub.infrastructure.models import (
    AwsCustomerConnectionRow,
    CustomerVpsRow,
    ServerConfigurationOperationRow,
    ServerVerificationOperationRow,
    TerraformRunRow,
    TerraformStackRow,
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
            operation_row = await session.scalar(
                select(ServerConfigurationOperationRow)
                .where(ServerConfigurationOperationRow.id == operation_id)
                .with_for_update()
            )
            if operation_row is None:
                return None
            operation = _configuration(operation_row)
            server_row = await session.scalar(
                select(CustomerVpsRow)
                .where(
                    CustomerVpsRow.organization_id == operation.organization_id,
                    CustomerVpsRow.id == operation.server_id,
                )
                .with_for_update()
            )
            return ServerConfigurationCandidate(
                operation=operation,
                observed_at=await database_now(session, clock="wall"),
                server=None if server_row is None else _server(server_row),
                credential_ciphertext=(
                    None if server_row is None else server_row.credential_ciphertext
                ),
                credential_key_id=None if server_row is None else server_row.credential_key_id,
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
            current_row = await session.scalar(
                select(ServerConfigurationOperationRow)
                .where(ServerConfigurationOperationRow.id == expected.id)
                .with_for_update()
            )
            if current_row is None or _configuration(current_row) != expected:
                return False
            if expected_server_version is not None:
                server_row = await session.scalar(
                    select(CustomerVpsRow)
                    .where(
                        CustomerVpsRow.organization_id == expected.organization_id,
                        CustomerVpsRow.id == expected.server_id,
                    )
                    .with_for_update()
                )
                if server_row is None or server_row.version != expected_server_version:
                    return False
            _apply_configuration(current_row, operation)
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
            operation_row = await session.scalar(
                select(ServerVerificationOperationRow)
                .where(ServerVerificationOperationRow.id == operation_id)
                .with_for_update()
            )
            if operation_row is None:
                return None
            operation = _verification(operation_row)
            server_row = await session.scalar(
                select(CustomerVpsRow)
                .where(
                    CustomerVpsRow.organization_id == operation.organization_id,
                    CustomerVpsRow.id == operation.server_id,
                )
                .with_for_update()
            )
            return ServerVerificationCandidate(
                operation=operation,
                observed_at=await database_now(session, clock="wall"),
                server=None if server_row is None else _server(server_row),
                credential_ciphertext=(
                    None if server_row is None else server_row.credential_ciphertext
                ),
                credential_key_id=None if server_row is None else server_row.credential_key_id,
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
            operation_row = await session.scalar(
                select(ServerVerificationOperationRow)
                .where(ServerVerificationOperationRow.id == expected.id)
                .with_for_update()
            )
            if operation_row is None or _verification(operation_row) != expected:
                return False
            if expected_server_version is not None or server is not None:
                if expected_server_version is None:
                    raise ValueError("Server verification transition requires an expected version")
                server_row = await session.scalar(
                    select(CustomerVpsRow)
                    .where(
                        CustomerVpsRow.organization_id == expected.organization_id,
                        CustomerVpsRow.id == expected.server_id,
                    )
                    .with_for_update()
                )
                if server_row is None or server_row.version != expected_server_version:
                    return False
                if server is not None:
                    changed = await session.scalar(
                        update(CustomerVpsRow)
                        .where(
                            CustomerVpsRow.id == server.id,
                            CustomerVpsRow.organization_id == server.organization_id,
                            CustomerVpsRow.version == expected_server_version,
                            CustomerVpsRow.status != CustomerServerStatus.DISCONNECTED.value,
                        )
                        .values(
                            status=server.status.value,
                            version=server.version,
                            verified_at=server.verified_at,
                            inspection=(
                                None if server.inspection is None else asdict(server.inspection)
                            ),
                        )
                        .returning(CustomerVpsRow.id)
                    )
                    if changed is None:
                        return False
            _apply_verification(operation_row, operation)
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
            return await database_now(session, clock="wall")

    async def load(self, run_id: UUID) -> TerraformExecutionCandidate | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(select(TerraformRunRow).where(TerraformRunRow.id == run_id))
            if row is None:
                return None
            stack_row = await session.scalar(
                select(TerraformStackRow)
                .where(
                    TerraformStackRow.organization_id == row.organization_id,
                    TerraformStackRow.id == row.stack_id,
                )
                .with_for_update()
            )
            if stack_row is None:
                return None
            stack = _stack(stack_row)
            connection_row = await session.scalar(
                select(AwsCustomerConnectionRow)
                .where(
                    AwsCustomerConnectionRow.organization_id == row.organization_id,
                    AwsCustomerConnectionRow.id == stack.connection_id,
                )
                .with_for_update()
            )
            run_row = await session.scalar(
                select(TerraformRunRow).where(TerraformRunRow.id == run_id).with_for_update()
            )
            run = None if run_row is None else _run(run_row)
            if (
                run is None
                or run.organization_id != row.organization_id
                or run.stack_id != stack.id
            ):
                return None
            return TerraformExecutionCandidate(
                run=run,
                stack=stack,
                connection=None if connection_row is None else _aws_connection(connection_row),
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
            stack_row = await session.scalar(
                select(TerraformStackRow)
                .where(
                    TerraformStackRow.organization_id == row.organization_id,
                    TerraformStackRow.id == row.stack_id,
                )
                .with_for_update()
            )
            current_stack = None if stack_row is None else _stack(stack_row)
            if current_stack is None or current_stack.version != expected_stack_version:
                return False
            connection_row = await session.scalar(
                select(AwsCustomerConnectionRow)
                .where(
                    AwsCustomerConnectionRow.organization_id == row.organization_id,
                    AwsCustomerConnectionRow.id == current_stack.connection_id,
                )
                .with_for_update()
            )
            if expected_connection_version is not None and (
                connection_row is None or connection_row.version != expected_connection_version
            ):
                return False
            current_run_row = await session.scalar(
                select(TerraformRunRow).where(TerraformRunRow.id == expected.id).with_for_update()
            )
            current_run = None if current_run_row is None else _run(current_run_row)
            if current_run != expected:
                return False
            if stack is not None:
                changed = await session.scalar(
                    update(TerraformStackRow)
                    .where(
                        TerraformStackRow.id == stack.id,
                        TerraformStackRow.organization_id == stack.organization_id,
                        TerraformStackRow.version == expected_stack_version,
                    )
                    .values(
                        status=stack.status.value,
                        version=stack.version,
                        active_run_id=stack.active_run_id,
                        updated_at=stack.updated_at,
                    )
                    .returning(TerraformStackRow.id)
                )
                if changed is None:
                    return False
            if current_run_row is None:
                return False
            _apply_run(current_run_row, run)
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


def _server(row: CustomerVpsRow) -> CustomerVps:
    inspection = (
        None if row.inspection is None else VpsInspection(**cast(dict[str, Any], row.inspection))
    )
    return CustomerVps(
        id=row.id,
        organization_id=row.organization_id,
        name=row.name,
        hostname=row.hostname,
        port=row.port,
        username=row.username,
        host_key_fingerprint=row.host_key_fingerprint,
        status=CustomerServerStatus(row.status),
        version=row.version,
        created_at=row.created_at,
        verified_at=row.verified_at,
        inspection=inspection,
    )


def _configuration(row: ServerConfigurationOperationRow) -> ServerConfigurationOperation:
    return ServerConfigurationOperation(
        id=row.id,
        organization_id=row.organization_id,
        server_id=row.server_id,
        expected_server_version=row.expected_server_version,
        status=ServerConfigurationStatus(row.status),
        attempts=row.attempts,
        dispatch_generation=row.dispatch_generation,
        created_at=row.created_at,
        next_attempt_at=row.next_attempt_at,
        deadline_at=row.deadline_at,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
        completed_at=row.completed_at,
        error_code=row.error_code,
        deployment_public_key=row.deployment_public_key,
    )


def _apply_configuration(
    row: ServerConfigurationOperationRow, operation: ServerConfigurationOperation
) -> None:
    row.status = operation.status.value
    row.attempts = operation.attempts
    row.dispatch_generation = operation.dispatch_generation
    row.next_attempt_at = operation.next_attempt_at
    row.deadline_at = operation.deadline_at
    row.claim_token = operation.claim_token
    row.claim_expires_at = operation.claim_expires_at
    row.completed_at = operation.completed_at
    row.error_code = operation.error_code
    row.deployment_public_key = operation.deployment_public_key


def _verification(row: ServerVerificationOperationRow) -> ServerVerificationOperation:
    return ServerVerificationOperation(
        id=row.id,
        organization_id=row.organization_id,
        server_id=row.server_id,
        expected_server_version=row.expected_server_version,
        status=ServerVerificationStatus(row.status),
        attempts=row.attempts,
        dispatch_generation=row.dispatch_generation,
        created_at=row.created_at,
        next_attempt_at=row.next_attempt_at,
        deadline_at=row.deadline_at,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
        completed_at=row.completed_at,
        error_code=row.error_code,
    )


def _apply_verification(
    row: ServerVerificationOperationRow, operation: ServerVerificationOperation
) -> None:
    row.status = operation.status.value
    row.attempts = operation.attempts
    row.dispatch_generation = operation.dispatch_generation
    row.next_attempt_at = operation.next_attempt_at
    row.deadline_at = operation.deadline_at
    row.claim_token = operation.claim_token
    row.claim_expires_at = operation.claim_expires_at
    row.completed_at = operation.completed_at
    row.error_code = operation.error_code


def _aws_connection(row: AwsCustomerConnectionRow) -> AwsCustomerConnection:
    return AwsCustomerConnection(
        id=row.id,
        organization_id=row.organization_id,
        role_arn=row.role_arn,
        external_id=row.external_id,
        region=row.region,
        state_bucket=row.state_bucket,
        state_key_prefix=row.state_key_prefix,
        status=AwsConnectionStatus(row.status),
        version=row.version,
        created_at=row.created_at,
        verified_at=row.verified_at,
        verified_account_id=row.verified_account_id,
    )


def _stack(row: TerraformStackRow) -> TerraformStack:
    raw = row.configuration
    return TerraformStack(
        id=row.id,
        organization_id=row.organization_id,
        connection_id=row.connection_id,
        name=row.name,
        blueprint=row.blueprint,
        blueprint_version=row.blueprint_version,
        configuration=AwsVpsStackConfiguration(
            ssh_public_key=cast(str, raw["ssh_public_key"]),
            management_cidr=cast(str, raw["management_cidr"]),
            network_cidr=cast(str, raw["network_cidr"]),
            instance_type=cast(str, raw["instance_type"]),
            database_storage_gib=cast(int, raw["database_storage_gib"]),
        ),
        status=TerraformStackStatus(row.status),
        revision=row.revision,
        version=row.version,
        active_run_id=row.active_run_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _run(row: TerraformRunRow) -> TerraformRun:
    return TerraformRun(
        id=row.id,
        organization_id=row.organization_id,
        stack_id=row.stack_id,
        stack_revision=row.stack_revision,
        status=TerraformRunStatus(row.status),
        attempts=row.attempts,
        dispatch_generation=row.dispatch_generation,
        created_at=row.created_at,
        updated_at=row.updated_at,
        deadline_at=row.deadline_at,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
        plan_digest=row.plan_digest,
        plan_storage_key=row.plan_storage_key,
        plan_summary=tuple(row.plan_summary) if row.plan_summary is not None else None,
        approved_by=row.approved_by,
        approved_at=row.approved_at,
        outputs=row.outputs,
        completed_at=row.completed_at,
        error_code=row.error_code,
    )


def _apply_run(row: TerraformRunRow, run: TerraformRun) -> None:
    row.stack_revision = run.stack_revision
    row.status = run.status.value
    row.attempts = run.attempts
    row.dispatch_generation = run.dispatch_generation
    row.created_at = run.created_at
    row.updated_at = run.updated_at
    row.deadline_at = run.deadline_at
    row.claim_token = run.claim_token
    row.claim_expires_at = run.claim_expires_at
    row.plan_digest = run.plan_digest
    row.plan_storage_key = run.plan_storage_key
    row.plan_summary = list(run.plan_summary) if run.plan_summary is not None else None
    row.approved_by = run.approved_by
    row.approved_at = run.approved_at
    row.outputs = run.outputs
    row.completed_at = run.completed_at
    row.error_code = run.error_code
