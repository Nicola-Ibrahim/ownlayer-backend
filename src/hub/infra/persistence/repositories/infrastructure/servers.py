"""Persistence adapters for servers aggregates."""

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerVerificationRepository,
)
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
from hub.infra.persistence.models.infrastructure import (
    CustomerVpsRow,
    ServerConfigurationOperationRow,
    ServerVerificationOperationRow,
)


class SQLAlchemyCustomerVpsRepository(CustomerVpsRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        return datetime.now(UTC)

    async def add(
        self,
        server: CustomerVps,
        *,
        credential_ciphertext: bytes,
        credential_key_id: str,
    ) -> bool:
        result = await self._session.execute(
            insert(CustomerVpsRow)
            .values(
                id=server.id,
                organization_id=server.organization_id,
                name=server.name,
                hostname=server.hostname,
                port=server.port,
                username=server.username,
                host_key_fingerprint=server.host_key_fingerprint,
                status=server.status.value,
                version=server.version,
                created_at=server.created_at,
                verified_at=server.verified_at,
                inspection=_inspection_dict(server.inspection),
                credential_ciphertext=credential_ciphertext,
                credential_key_id=credential_key_id,
            )
            .on_conflict_do_nothing(constraint="uq_customer_vps_name")
            .returning(CustomerVpsRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def get(self, *, organization_id: UUID, server_id: UUID) -> CustomerVps | None:
        row = await self._session.scalar(
            select(CustomerVpsRow).where(
                CustomerVpsRow.organization_id == organization_id,
                CustomerVpsRow.id == server_id,
            )
        )
        return None if row is None else _server(row)

    async def get_for_update(
        self, *, organization_id: UUID, server_id: UUID
    ) -> tuple[CustomerVps, bytes | None, str | None] | None:
        row = await self._session.scalar(
            select(CustomerVpsRow)
            .where(
                CustomerVpsRow.organization_id == organization_id,
                CustomerVpsRow.id == server_id,
            )
            .with_for_update()
        )
        if row is None:
            return None
        return _server(row), row.credential_ciphertext, row.credential_key_id

    async def list(
        self, *, organization_id: UUID, after: UUID | None, limit: int
    ) -> tuple[CustomerVps, ...]:
        statement = select(CustomerVpsRow).where(CustomerVpsRow.organization_id == organization_id)
        if after is not None:
            statement = statement.where(CustomerVpsRow.id > after)
        rows = await self._session.scalars(statement.order_by(CustomerVpsRow.id).limit(limit))
        return tuple(_server(row) for row in rows)

    async def save(self, server: CustomerVps, *, expected_version: int) -> bool:
        result = await self._session.execute(
            update(CustomerVpsRow)
            .where(
                CustomerVpsRow.id == server.id,
                CustomerVpsRow.organization_id == server.organization_id,
                CustomerVpsRow.version == expected_version,
                CustomerVpsRow.status != CustomerServerStatus.DISCONNECTED.value,
            )
            .values(
                status=server.status.value,
                version=server.version,
                verified_at=server.verified_at,
                inspection=_inspection_dict(server.inspection),
            )
            .returning(CustomerVpsRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def disconnect(self, server: CustomerVps, *, expected_version: int) -> bool:
        result = await self._session.execute(
            update(CustomerVpsRow)
            .where(
                CustomerVpsRow.id == server.id,
                CustomerVpsRow.organization_id == server.organization_id,
                CustomerVpsRow.version == expected_version,
            )
            .values(
                status=CustomerServerStatus.DISCONNECTED.value,
                version=server.version,
                inspection=None,
                credential_ciphertext=None,
                credential_key_id=None,
                deployment_credential_ciphertext=None,
                deployment_credential_key_id=None,
            )
            .returning(CustomerVpsRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def save_deployment_credential(
        self,
        server: CustomerVps,
        *,
        ciphertext: bytes,
        key_id: str,
        expected_version: int,
    ) -> bool:
        result = await self._session.execute(
            update(CustomerVpsRow)
            .where(
                CustomerVpsRow.id == server.id,
                CustomerVpsRow.organization_id == server.organization_id,
                CustomerVpsRow.version == expected_version,
                CustomerVpsRow.status == CustomerServerStatus.VERIFIED.value,
            )
            .values(
                version=server.version,
                deployment_credential_ciphertext=ciphertext,
                deployment_credential_key_id=key_id,
            )
            .returning(CustomerVpsRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def get_deployment_credential(
        self, *, organization_id: UUID, server_id: UUID
    ) -> tuple[bytes | None, str | None]:
        row = await self._session.execute(
            select(
                CustomerVpsRow.deployment_credential_ciphertext,
                CustomerVpsRow.deployment_credential_key_id,
            ).where(
                CustomerVpsRow.organization_id == organization_id,
                CustomerVpsRow.id == server_id,
                CustomerVpsRow.status == CustomerServerStatus.VERIFIED.value,
            )
        )
        credential = row.one_or_none()
        return (None, None) if credential is None else (credential[0], credential[1])


def _inspection_dict(inspection: VpsInspection | None) -> dict[str, object] | None:
    return None if inspection is None else asdict(inspection)


def _server(row: CustomerVpsRow) -> CustomerVps:
    raw_inspection = row.inspection
    inspection = (
        None if raw_inspection is None else VpsInspection(**cast(dict[str, Any], raw_inspection))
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


class SQLAlchemyServerVerificationRepository(ServerVerificationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, operation: ServerVerificationOperation) -> bool:
        result = await self._session.execute(
            insert(ServerVerificationOperationRow)
            .values(**_operation_values(operation))
            .on_conflict_do_nothing(
                index_elements=["organization_id", "server_id"],
                index_where=text("status IN ('pending', 'running')"),
            )
            .returning(ServerVerificationOperationRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def get_active(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerVerificationOperation | None:
        row = await self._session.scalar(
            select(ServerVerificationOperationRow).where(
                ServerVerificationOperationRow.organization_id == organization_id,
                ServerVerificationOperationRow.server_id == server_id,
                ServerVerificationOperationRow.status.in_(
                    (
                        ServerVerificationStatus.PENDING.value,
                        ServerVerificationStatus.RUNNING.value,
                    )
                ),
            )
        )
        return None if row is None else _operation(row)

    async def get_active_for_update(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerVerificationOperation | None:
        row = await self._session.scalar(
            select(ServerVerificationOperationRow)
            .where(
                ServerVerificationOperationRow.organization_id == organization_id,
                ServerVerificationOperationRow.server_id == server_id,
                ServerVerificationOperationRow.status.in_(
                    (ServerVerificationStatus.PENDING.value, ServerVerificationStatus.RUNNING.value)
                ),
            )
            .with_for_update()
        )
        return None if row is None else _operation(row)

    async def get_latest(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerVerificationOperation | None:
        row = await self._session.scalar(
            select(ServerVerificationOperationRow)
            .where(
                ServerVerificationOperationRow.organization_id == organization_id,
                ServerVerificationOperationRow.server_id == server_id,
            )
            .order_by(ServerVerificationOperationRow.created_at.desc())
            .limit(1)
        )
        return None if row is None else _operation(row)

    async def get_by_id(
        self, *, organization_id: UUID, server_id: UUID, operation_id: UUID
    ) -> ServerVerificationOperation | None:
        row = await self._session.scalar(
            select(ServerVerificationOperationRow).where(
                ServerVerificationOperationRow.id == operation_id,
                ServerVerificationOperationRow.organization_id == organization_id,
                ServerVerificationOperationRow.server_id == server_id,
            )
        )
        return None if row is None else _operation(row)

    async def get_for_update(self, operation_id: UUID) -> ServerVerificationOperation | None:
        row = await self._session.scalar(
            select(ServerVerificationOperationRow)
            .where(ServerVerificationOperationRow.id == operation_id)
            .with_for_update()
        )
        return None if row is None else _operation(row)

    async def save(self, operation: ServerVerificationOperation) -> None:
        await self._session.execute(
            update(ServerVerificationOperationRow)
            .where(ServerVerificationOperationRow.id == operation.id)
            .values(**_operation_values(operation))
        )


def _operation_values(operation: ServerVerificationOperation) -> dict[str, object]:
    return {
        "id": operation.id,
        "organization_id": operation.organization_id,
        "server_id": operation.server_id,
        "expected_server_version": operation.expected_server_version,
        "status": operation.status.value,
        "attempts": operation.attempts,
        "dispatch_generation": operation.dispatch_generation,
        "created_at": operation.created_at,
        "next_attempt_at": operation.next_attempt_at,
        "deadline_at": operation.deadline_at,
        "claim_token": operation.claim_token,
        "claim_expires_at": operation.claim_expires_at,
        "completed_at": operation.completed_at,
        "error_code": operation.error_code,
    }


def _operation(row: ServerVerificationOperationRow) -> ServerVerificationOperation:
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


class SQLAlchemyServerConfigurationRepository(ServerConfigurationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, operation: ServerConfigurationOperation) -> bool:
        result = await self._session.execute(
            insert(ServerConfigurationOperationRow)
            .values(**_configuration_values(operation))
            .on_conflict_do_nothing(
                index_elements=["organization_id", "server_id"],
                index_where=text("status IN ('pending', 'running')"),
            )
            .returning(ServerConfigurationOperationRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def get_active(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerConfigurationOperation | None:
        row = await self._session.scalar(
            select(ServerConfigurationOperationRow).where(
                ServerConfigurationOperationRow.organization_id == organization_id,
                ServerConfigurationOperationRow.server_id == server_id,
                ServerConfigurationOperationRow.status.in_(
                    (
                        ServerConfigurationStatus.PENDING.value,
                        ServerConfigurationStatus.RUNNING.value,
                    )
                ),
            )
        )
        return None if row is None else _configuration(row)

    async def get_active_for_update(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerConfigurationOperation | None:
        row = await self._session.scalar(
            select(ServerConfigurationOperationRow)
            .where(
                ServerConfigurationOperationRow.organization_id == organization_id,
                ServerConfigurationOperationRow.server_id == server_id,
                ServerConfigurationOperationRow.status.in_(
                    (
                        ServerConfigurationStatus.PENDING.value,
                        ServerConfigurationStatus.RUNNING.value,
                    )
                ),
            )
            .with_for_update()
        )
        return None if row is None else _configuration(row)

    async def get_latest(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerConfigurationOperation | None:
        row = await self._session.scalar(
            select(ServerConfigurationOperationRow)
            .where(
                ServerConfigurationOperationRow.organization_id == organization_id,
                ServerConfigurationOperationRow.server_id == server_id,
            )
            .order_by(ServerConfigurationOperationRow.created_at.desc())
            .limit(1)
        )
        return None if row is None else _configuration(row)

    async def get_by_id(
        self, *, organization_id: UUID, server_id: UUID, operation_id: UUID
    ) -> ServerConfigurationOperation | None:
        row = await self._session.scalar(
            select(ServerConfigurationOperationRow).where(
                ServerConfigurationOperationRow.id == operation_id,
                ServerConfigurationOperationRow.organization_id == organization_id,
                ServerConfigurationOperationRow.server_id == server_id,
            )
        )
        return None if row is None else _configuration(row)

    async def get_for_update(self, operation_id: UUID) -> ServerConfigurationOperation | None:
        row = await self._session.scalar(
            select(ServerConfigurationOperationRow)
            .where(ServerConfigurationOperationRow.id == operation_id)
            .with_for_update()
        )
        return None if row is None else _configuration(row)

    async def save(self, operation: ServerConfigurationOperation) -> None:
        await self._session.execute(
            update(ServerConfigurationOperationRow)
            .where(ServerConfigurationOperationRow.id == operation.id)
            .values(**_configuration_values(operation))
        )


def _configuration_values(operation: ServerConfigurationOperation) -> dict[str, object]:
    return {
        "id": operation.id,
        "organization_id": operation.organization_id,
        "server_id": operation.server_id,
        "expected_server_version": operation.expected_server_version,
        "status": operation.status.value,
        "attempts": operation.attempts,
        "dispatch_generation": operation.dispatch_generation,
        "created_at": operation.created_at,
        "next_attempt_at": operation.next_attempt_at,
        "deadline_at": operation.deadline_at,
        "claim_token": operation.claim_token,
        "claim_expires_at": operation.claim_expires_at,
        "completed_at": operation.completed_at,
        "error_code": operation.error_code,
        "deployment_public_key": operation.deployment_public_key,
    }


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
