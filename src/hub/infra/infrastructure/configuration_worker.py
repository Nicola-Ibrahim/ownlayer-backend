"""Isolated executor for durable approved customer VPS runtime operations."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.interfaces.infrastructure import (
    ServerConfigurationError,
    ServerConfigurator,
    ServerCredentialCipherError,
)
from hub.domain.errors import DomainError
from hub.domain.infrastructure.server import CustomerServerStatus
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationOperation,
    ServerConfigurationStatus,
)
from hub.infra.persistence.models.infrastructure import ServerConfigurationOperationRow
from hub.infra.persistence.outbox import enqueue_server_configuration
from hub.infra.persistence.repositories.infrastructure.servers import (
    SQLAlchemyCustomerVpsRepository,
    SQLAlchemyServerConfigurationRepository,
)
from hub.infra.security.server_credentials import FernetServerCredentialCipher

_TERMINAL = {
    ServerConfigurationStatus.SUCCEEDED,
    ServerConfigurationStatus.FAILED,
    ServerConfigurationStatus.CANCELLED,
}


class CustomerVpsConfigurationProcessor:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        cipher: FernetServerCredentialCipher,
        configurator: ServerConfigurator,
    ) -> None:
        self._sessions = sessions
        self._cipher = cipher
        self._configurator = configurator

    async def process(self, operation_id: UUID) -> None:
        claim_token = uuid4()
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            configurations = SQLAlchemyServerConfigurationRepository(session)
            operation = await configurations.get_for_update(operation_id)
            if operation is None or operation.status in _TERMINAL:
                return
            reclaimable = (
                operation.status is ServerConfigurationStatus.RUNNING
                and operation.claim_expires_at is not None
                and operation.claim_expires_at <= now
            )
            if operation.status is ServerConfigurationStatus.RUNNING and not reclaimable:
                return
            if operation.deadline_at <= now or (operation.attempts >= 3 and reclaimable):
                await configurations.save(operation.expire(now=now))
                return
            if operation.next_attempt_at > now:
                return
            claimed = operation.claim(
                token=claim_token,
                now=now,
                duration=timedelta(minutes=35),
            )
            await configurations.save(claimed)
            servers = SQLAlchemyCustomerVpsRepository(session)
            record = await servers.get_for_update(
                organization_id=operation.organization_id,
                server_id=operation.server_id,
            )
            if record is None:
                await self._finish_failure(
                    session, configurations, claimed, claim_token, "server_unavailable", False
                )
                return
            server, ciphertext, key_id = record
            if (
                server.version != operation.expected_server_version
                or server.status is not CustomerServerStatus.VERIFIED
                or ciphertext is None
                or key_id is None
            ):
                await self._finish_failure(
                    session, configurations, claimed, claim_token, "server_changed", False
                )
                return
            try:
                private_key = self._cipher.decrypt(
                    server_id=server.id,
                    organization_id=server.organization_id,
                    ciphertext=ciphertext,
                    key_id=key_id,
                )
            except ServerCredentialCipherError:
                await self._finish_failure(
                    session, configurations, claimed, claim_token, "credentials_unavailable", False
                )
                return

        try:
            await self._configurator.configure(
                server,
                private_key,
                deployment_public_key=operation.deployment_public_key,
            )
        except ServerConfigurationError:
            await self._persist_failure(operation_id, claim_token, "configuration_failed", True)
            return
        except Exception:
            await self._persist_failure(operation_id, claim_token, "configuration_error", True)
            return

        async with self._sessions() as session, session.begin():
            configurations = SQLAlchemyServerConfigurationRepository(session)
            current = await configurations.get_for_update(operation_id)
            if current is None:
                return
            servers = SQLAlchemyCustomerVpsRepository(session)
            record = await servers.get_for_update(
                organization_id=current.organization_id,
                server_id=current.server_id,
            )
            if record is None:
                await self._finish_failure(
                    session, configurations, current, claim_token, "server_unavailable", False
                )
                return
            current_server, _, _ = record
            if (
                current_server.version != current.expected_server_version
                or current_server.status is not CustomerServerStatus.VERIFIED
            ):
                await self._finish_failure(
                    session, configurations, current, claim_token, "server_changed", False
                )
                return
            try:
                await configurations.save(current.succeed(token=claim_token, now=datetime.now(UTC)))
            except DomainError:
                return

    async def _persist_failure(
        self, operation_id: UUID, claim_token: UUID, error_code: str, retryable: bool
    ) -> None:
        async with self._sessions() as session, session.begin():
            configurations = SQLAlchemyServerConfigurationRepository(session)
            operation = await configurations.get_for_update(operation_id)
            if operation is not None:
                await self._finish_failure(
                    session, configurations, operation, claim_token, error_code, retryable
                )

    async def _finish_failure(
        self,
        session: AsyncSession,
        configurations: SQLAlchemyServerConfigurationRepository,
        operation: ServerConfigurationOperation,
        claim_token: UUID,
        error_code: str,
        retryable: bool,
    ) -> None:
        now = datetime.now(UTC)
        try:
            failed = operation.fail(
                token=claim_token,
                now=now,
                error_code=error_code,
                retryable=retryable,
            )
        except DomainError:
            return
        await configurations.save(failed)
        if failed.status is ServerConfigurationStatus.PENDING:
            await enqueue_server_configuration(
                session,
                failed.id,
                failed.next_attempt_at,
                generation=failed.dispatch_generation,
            )

    async def recover_due(self) -> None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            rows = list(
                (
                    await session.scalars(
                        select(ServerConfigurationOperationRow)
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
                                (ServerConfigurationOperationRow.deadline_at <= now),
                            ),
                        )
                        .order_by(ServerConfigurationOperationRow.created_at)
                        .limit(100)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            configurations = SQLAlchemyServerConfigurationRepository(session)
            for row in rows:
                operation = await configurations.get_for_update(row.id)
                if operation is None:
                    continue
                if (
                    operation.status is ServerConfigurationStatus.RUNNING
                    and operation.claim_expires_at is not None
                    and operation.claim_expires_at > now
                ):
                    continue
                if operation.deadline_at <= now or (
                    operation.attempts >= 3
                    and operation.status is ServerConfigurationStatus.RUNNING
                ):
                    await configurations.save(operation.expire(now=now))
                    continue
                recovered = operation.rearm(now=now)
                await configurations.save(recovered)
                await enqueue_server_configuration(
                    session,
                    recovered.id,
                    recovered.next_attempt_at,
                    generation=recovered.dispatch_generation,
                )
