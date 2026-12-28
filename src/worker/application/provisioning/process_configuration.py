"""Durable customer VPS runtime configuration orchestration."""

from datetime import timedelta
from uuid import UUID, uuid4

from hub.application.interfaces.infrastructure import (
    ServerCredentialCipher,
    ServerCredentialCipherError,
)
from hub.application.messages.infrastructure import ServerConfigurationRequested
from hub.domain.errors import DomainError
from hub.domain.execution.claim import claim_is_expired
from hub.domain.infrastructure.server import CustomerServerStatus
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationStatus,
)
from worker.application.interfaces.infrastructure import (
    ServerConfigurationError,
    ServerConfigurationExecution,
    ServerConfigurator,
)

_CLAIM_DURATION = timedelta(minutes=35)
_TERMINAL = frozenset(
    {
        ServerConfigurationStatus.SUCCEEDED,
        ServerConfigurationStatus.FAILED,
        ServerConfigurationStatus.CANCELLED,
    }
)


class ProcessServerConfigurationHandler:
    def __init__(
        self,
        execution: ServerConfigurationExecution,
        cipher: ServerCredentialCipher,
        configurator: ServerConfigurator,
    ) -> None:
        self._execution = execution
        self._cipher = cipher
        self._configurator = configurator

    async def execute(self, operation_id: UUID) -> None:
        candidate = await self._execution.load(operation_id)
        if candidate is None or candidate.operation.status in _TERMINAL:
            return
        operation = candidate.operation
        now = candidate.observed_at
        reclaimable = operation.status is ServerConfigurationStatus.RUNNING and claim_is_expired(
            claim_expires_at=operation.claim_expires_at, now=now
        )
        if operation.status is ServerConfigurationStatus.RUNNING and not reclaimable:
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
        server = candidate.server
        if (
            server is None
            or server.version != claimed.expected_server_version
            or server.status is not CustomerServerStatus.VERIFIED
        ):
            await self._fail(operation_id, claim_token, "server_changed", retryable=False)
            return
        if candidate.credential_ciphertext is None or candidate.credential_key_id is None:
            await self._fail(operation_id, claim_token, "credentials_unavailable", retryable=False)
            return
        try:
            private_key = self._cipher.decrypt(
                server_id=server.id,
                organization_id=server.organization_id,
                ciphertext=candidate.credential_ciphertext,
                key_id=candidate.credential_key_id,
            )
        except ServerCredentialCipherError:
            await self._fail(operation_id, claim_token, "credentials_unavailable", retryable=False)
            return

        try:
            await self._configurator.configure(
                server,
                private_key,
                deployment_public_key=operation.deployment_public_key,
            )
        except ServerConfigurationError:
            await self._fail(operation_id, claim_token, "configuration_failed", retryable=True)
            return
        except Exception:
            await self._fail(operation_id, claim_token, "configuration_error", retryable=True)
            return

        current = await self._execution.load(operation_id)
        if current is None or current.operation.claim_token != claim_token:
            return
        if (
            current.server is None
            or current.server.version != current.operation.expected_server_version
            or current.server.status is not CustomerServerStatus.VERIFIED
        ):
            await self._fail(operation_id, claim_token, "server_changed", retryable=False)
            return
        try:
            completed = current.operation.succeed(
                token=claim_token,
                now=current.observed_at,
            )
        except DomainError:
            return
        persisted = await self._execution.persist(
            expected=current.operation,
            operation=completed,
            expected_server_version=current.server.version,
        )
        if not persisted:
            await self._fail(operation_id, claim_token, "server_changed", retryable=False)

    async def recover_due(self, *, limit: int = 100) -> int:
        now = await self._execution.current_time()
        operation_ids = await self._execution.recoverable_ids(now=now, limit=limit)
        recovered = 0
        for operation_id in operation_ids:
            candidate = await self._execution.load(operation_id)
            if candidate is None:
                continue
            operation = candidate.operation
            if operation.status is ServerConfigurationStatus.RUNNING and (
                not claim_is_expired(claim_expires_at=operation.claim_expires_at, now=now)
            ):
                continue
            try:
                if operation.deadline_at <= now or operation.attempts >= 3:
                    updated = operation.expire(now=now)
                    did_persist = await self._execution.persist(
                        expected=operation,
                        operation=updated,
                    )
                else:
                    updated = operation.rearm(now=now)
                    did_persist = await self._execution.persist(
                        expected=operation,
                        operation=updated,
                        message=ServerConfigurationRequested(
                            updated.id,
                            updated.dispatch_generation,
                        ),
                        available_at=updated.next_attempt_at,
                    )
            except DomainError:
                continue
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
            ServerConfigurationRequested(failed.id, failed.dispatch_generation)
            if failed.status is ServerConfigurationStatus.PENDING
            else None
        )
        await self._execution.persist(
            expected=current.operation,
            operation=failed,
            expected_server_version=(
                current.server.version if current.server is not None else None
            ),
            message=message,
            available_at=failed.next_attempt_at if message is not None else None,
        )
