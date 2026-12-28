"""Durable customer VPS verification orchestration."""

from datetime import timedelta
from uuid import UUID, uuid4

from hub.application.interfaces.infrastructure import (
    ServerCredentialCipher,
    ServerCredentialCipherError,
    VpsVerificationError,
    VpsVerificationProvider,
)
from hub.application.messages.infrastructure import ServerVerificationRequested
from hub.domain.errors import DomainError
from hub.domain.execution.claim import claim_is_expired
from hub.domain.infrastructure.server_verification import (
    ServerVerificationStatus,
)
from worker.application.interfaces.infrastructure import ServerVerificationExecution

_CLAIM_DURATION = timedelta(seconds=60)
_TERMINAL = frozenset(
    {
        ServerVerificationStatus.SUCCEEDED,
        ServerVerificationStatus.FAILED,
        ServerVerificationStatus.CANCELLED,
    }
)


class ProcessServerVerificationHandler:
    def __init__(
        self,
        execution: ServerVerificationExecution,
        cipher: ServerCredentialCipher,
        verifier: VpsVerificationProvider,
    ) -> None:
        self._execution = execution
        self._cipher = cipher
        self._verifier = verifier

    async def execute(self, operation_id: UUID) -> None:
        candidate = await self._execution.load(operation_id)
        if candidate is None or candidate.operation.status in _TERMINAL:
            return
        operation = candidate.operation
        now = candidate.observed_at
        reclaimable = operation.status is ServerVerificationStatus.RUNNING and claim_is_expired(
            claim_expires_at=operation.claim_expires_at, now=now
        )
        if operation.status is ServerVerificationStatus.RUNNING and not reclaimable:
            return
        if operation.deadline_at <= now or (operation.attempts >= 3 and reclaimable):
            await self._execution.persist(
                expected=operation,
                operation=operation.expire(now=now),
            )
            return
        if operation.next_attempt_at > now:
            return

        claim_token = uuid4()
        claimed = operation.claim(token=claim_token, now=now, duration=_CLAIM_DURATION)
        if not await self._execution.persist(
            expected=operation,
            operation=claimed,
            expected_server_version=(
                candidate.server.version if candidate.server is not None else None
            ),
        ):
            return
        if candidate.server is None:
            await self._fail(operation_id, claim_token, "server_unavailable", retryable=False)
            return
        if (
            candidate.server.version != claimed.expected_server_version
            or candidate.credential_ciphertext is None
            or candidate.credential_key_id is None
        ):
            await self._fail(operation_id, claim_token, "server_changed", retryable=False)
            return
        try:
            private_key = self._cipher.decrypt(
                server_id=candidate.server.id,
                organization_id=candidate.server.organization_id,
                ciphertext=candidate.credential_ciphertext,
                key_id=candidate.credential_key_id,
            )
        except ServerCredentialCipherError:
            await self._fail(operation_id, claim_token, "credentials_unavailable", retryable=False)
            return

        try:
            inspection = await self._verifier.verify(candidate.server, private_key)
        except VpsVerificationError:
            await self._fail(operation_id, claim_token, "connectivity_failed", retryable=True)
            return
        except Exception:
            await self._fail(operation_id, claim_token, "verification_error", retryable=True)
            return

        current = await self._execution.load(operation_id)
        if (
            current is None
            or current.server is None
            or current.operation.claim_token != claim_token
        ):
            return
        if current.server.version != current.operation.expected_server_version:
            await self._fail(operation_id, claim_token, "server_changed", retryable=False)
            return
        try:
            completed_at = current.observed_at
            verified_server = current.server.confirm_verification(
                inspection=inspection,
                now=completed_at,
            )
            completed = current.operation.succeed(token=claim_token, now=completed_at)
        except DomainError:
            await self._fail(operation_id, claim_token, "inspection_invalid", retryable=False)
            return
        await self._execution.persist(
            expected=current.operation,
            operation=completed,
            expected_server_version=current.server.version,
            server=verified_server,
        )

    async def recover_due(self, *, limit: int = 100) -> int:
        now = await self._execution.current_time()
        operation_ids = await self._execution.recoverable_ids(now=now, limit=limit)
        recovered = 0
        for operation_id in operation_ids:
            candidate = await self._execution.load(operation_id)
            if candidate is None:
                continue
            operation = candidate.operation
            if operation.status is ServerVerificationStatus.RUNNING and (
                not claim_is_expired(claim_expires_at=operation.claim_expires_at, now=now)
            ):
                continue
            if operation.deadline_at <= now or operation.attempts >= 3:
                try:
                    updated = operation.expire(now=now)
                except DomainError:
                    continue
                did_persist = await self._execution.persist(expected=operation, operation=updated)
            else:
                try:
                    updated = operation.rearm(now=now)
                except DomainError:
                    continue
                did_persist = await self._execution.persist(
                    expected=operation,
                    operation=updated,
                    message=ServerVerificationRequested(updated.id, updated.dispatch_generation),
                    available_at=updated.next_attempt_at,
                )
            recovered += int(did_persist)
        return recovered

    async def _fail(
        self,
        operation_id: UUID,
        claim_token: UUID,
        error_code: str,
        *,
        retryable: bool,
    ) -> None:
        current = await self._execution.load(operation_id)
        if current is None or current.operation.claim_token != claim_token:
            return
        try:
            failed = current.operation.fail(
                token=claim_token,
                now=current.observed_at,
                error_code=error_code,
                retryable=retryable,
            )
        except DomainError:
            return
        message = (
            ServerVerificationRequested(failed.id, failed.dispatch_generation)
            if failed.status is ServerVerificationStatus.PENDING
            else None
        )
        await self._execution.persist(
            expected=current.operation,
            operation=failed,
            message=message,
            available_at=failed.next_attempt_at if message is not None else None,
        )
