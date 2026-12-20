"""Isolated executor for durable customer VPS verification operations."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.interfaces.infrastructure import (
    ServerCredentialCipherError,
    VpsVerificationError,
)
from hub.domain.errors import DomainError
from hub.domain.infrastructure.server_verification import (
    ServerVerificationOperation,
    ServerVerificationStatus,
)
from hub.infra.infrastructure.openssh import OpenSshVpsVerifier
from hub.infra.persistence.models.infrastructure import ServerVerificationOperationRow
from hub.infra.persistence.outbox import enqueue_server_verification
from hub.infra.persistence.repositories.infrastructure.servers import (
    SQLAlchemyCustomerVpsRepository,
    SQLAlchemyServerVerificationRepository,
)
from hub.infra.security.server_credentials import FernetServerCredentialCipher


class CustomerVpsVerificationProcessor:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        cipher: FernetServerCredentialCipher,
    ) -> None:
        self._sessions = sessions
        self._cipher = cipher
        self._verifier = OpenSshVpsVerifier()

    async def process(self, operation_id: UUID) -> None:
        claim_token = uuid4()
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            operations = SQLAlchemyServerVerificationRepository(session)
            operation = await operations.get_for_update(operation_id)
            if operation is None or operation.status in _TERMINAL:
                return
            reclaimable = (
                operation.status is ServerVerificationStatus.RUNNING
                and operation.claim_expires_at is not None
                and operation.claim_expires_at <= now
            )
            if operation.status is ServerVerificationStatus.RUNNING and not reclaimable:
                return
            if operation.deadline_at <= now or (operation.attempts >= 3 and reclaimable):
                await operations.save(operation.expire(now=now))
                return
            if operation.next_attempt_at > now or operation.deadline_at <= now:
                return
            claimed = operation.claim(
                token=claim_token,
                now=now,
                duration=timedelta(seconds=60),
            )
            await operations.save(claimed)
            servers = SQLAlchemyCustomerVpsRepository(session)
            record = await servers.get_for_update(
                organization_id=operation.organization_id,
                server_id=operation.server_id,
            )
            if record is None:
                await self._finish_failure(
                    session,
                    operations,
                    claimed,
                    claim_token,
                    "server_unavailable",
                    retryable=False,
                )
                return
            server, ciphertext, key_id = record
            if (
                server.version != operation.expected_server_version
                or ciphertext is None
                or key_id is None
            ):
                await self._finish_failure(
                    session,
                    operations,
                    claimed,
                    claim_token,
                    "server_changed",
                    retryable=False,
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
                    session,
                    operations,
                    claimed,
                    claim_token,
                    "credentials_unavailable",
                    retryable=False,
                )
                return

        try:
            inspection = await self._verifier.verify(server, private_key)
        except VpsVerificationError:
            await self._persist_failure(operation_id, claim_token, "connectivity_failed", True)
            return
        except Exception:
            await self._persist_failure(operation_id, claim_token, "verification_error", True)
            return

        async with self._sessions() as session, session.begin():
            operations = SQLAlchemyServerVerificationRepository(session)
            current = await operations.get_for_update(operation_id)
            if current is None:
                return
            servers = SQLAlchemyCustomerVpsRepository(session)
            record = await servers.get_for_update(
                organization_id=current.organization_id,
                server_id=current.server_id,
            )
            if record is None:
                await self._finish_failure(
                    session,
                    operations,
                    current,
                    claim_token,
                    "server_unavailable",
                    retryable=False,
                )
                return
            current_server, _, _ = record
            if current_server.version != current.expected_server_version:
                await self._finish_failure(
                    session,
                    operations,
                    current,
                    claim_token,
                    "server_changed",
                    retryable=False,
                )
                return
            completed_at = datetime.now(UTC)
            try:
                verified_server = current_server.confirm_verification(
                    inspection=inspection,
                    now=completed_at,
                )
                completed = current.succeed(token=claim_token, now=completed_at)
            except DomainError:
                await self._finish_failure(
                    session,
                    operations,
                    current,
                    claim_token,
                    "inspection_invalid",
                    retryable=False,
                )
                return
            if not await servers.save(verified_server, expected_version=current_server.version):
                await self._finish_failure(
                    session,
                    operations,
                    current,
                    claim_token,
                    "server_changed",
                    retryable=False,
                )
                return
            await operations.save(completed)

    async def _persist_failure(
        self, operation_id: UUID, claim_token: UUID, error_code: str, retryable: bool
    ) -> None:
        async with self._sessions() as session, session.begin():
            operations = SQLAlchemyServerVerificationRepository(session)
            operation = await operations.get_for_update(operation_id)
            if operation is not None:
                await self._finish_failure(
                    session,
                    operations,
                    operation,
                    claim_token,
                    error_code,
                    retryable=retryable,
                )

    async def _finish_failure(
        self,
        session: AsyncSession,
        operations: SQLAlchemyServerVerificationRepository,
        operation: ServerVerificationOperation,
        claim_token: UUID,
        error_code: str,
        *,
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
        await operations.save(failed)
        if failed.status is ServerVerificationStatus.PENDING:
            await enqueue_server_verification(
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
                        select(ServerVerificationOperationRow)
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
                                (ServerVerificationOperationRow.deadline_at <= now),
                            ),
                        )
                        .order_by(ServerVerificationOperationRow.created_at)
                        .limit(100)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            for row in rows:
                operation = await SQLAlchemyServerVerificationRepository(session).get_for_update(
                    row.id
                )
                if operation is None:
                    continue
                if (
                    operation.status is ServerVerificationStatus.RUNNING
                    and operation.claim_expires_at is not None
                    and operation.claim_expires_at > now
                ):
                    continue
                if operation.deadline_at <= now or (
                    operation.attempts >= 3 and operation.status is ServerVerificationStatus.RUNNING
                ):
                    await SQLAlchemyServerVerificationRepository(session).save(
                        operation.expire(now=now)
                    )
                    continue
                recovered = operation.rearm(now=now)
                await SQLAlchemyServerVerificationRepository(session).save(recovered)
                await enqueue_server_verification(
                    session,
                    row.id,
                    recovered.next_attempt_at,
                    generation=recovered.dispatch_generation,
                )


_TERMINAL = {
    ServerVerificationStatus.SUCCEEDED,
    ServerVerificationStatus.FAILED,
    ServerVerificationStatus.CANCELLED,
}
