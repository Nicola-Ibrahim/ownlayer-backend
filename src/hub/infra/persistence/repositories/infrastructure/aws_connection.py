"""Persistence adapters for aws connection aggregates."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.infrastructure import (
    AwsCustomerConnectionRepository,
)
from hub.domain.infrastructure.aws_connection import (
    AwsConnectionStatus,
    AwsCustomerConnection,
)
from hub.infra.persistence.models.infrastructure import (
    AwsCustomerConnectionRow,
)


class SQLAlchemyAwsCustomerConnectionRepository(AwsCustomerConnectionRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        return datetime.now(UTC)

    async def add(self, connection: AwsCustomerConnection) -> bool:
        result = await self._session.execute(
            insert(AwsCustomerConnectionRow)
            .values(
                id=connection.id,
                organization_id=connection.organization_id,
                role_arn=connection.role_arn,
                external_id=connection.external_id,
                region=connection.region,
                state_bucket=connection.state_bucket,
                state_key_prefix=connection.state_key_prefix,
                status=connection.status.value,
                version=connection.version,
                created_at=connection.created_at,
                verified_at=connection.verified_at,
                verified_account_id=connection.verified_account_id,
            )
            .on_conflict_do_nothing(index_elements=[AwsCustomerConnectionRow.id])
            .returning(AwsCustomerConnectionRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def get(
        self, *, organization_id: UUID, connection_id: UUID
    ) -> AwsCustomerConnection | None:
        row = await self._session.scalar(
            select(AwsCustomerConnectionRow).where(
                AwsCustomerConnectionRow.organization_id == organization_id,
                AwsCustomerConnectionRow.id == connection_id,
            )
        )
        return None if row is None else _aws_connection(row)

    async def get_for_update(
        self, *, organization_id: UUID, connection_id: UUID
    ) -> AwsCustomerConnection | None:
        row = await self._session.scalar(
            select(AwsCustomerConnectionRow)
            .where(
                AwsCustomerConnectionRow.organization_id == organization_id,
                AwsCustomerConnectionRow.id == connection_id,
            )
            .with_for_update()
        )
        return None if row is None else _aws_connection(row)

    async def save(self, connection: AwsCustomerConnection, *, expected_version: int) -> bool:
        result = await self._session.execute(
            update(AwsCustomerConnectionRow)
            .where(
                AwsCustomerConnectionRow.id == connection.id,
                AwsCustomerConnectionRow.organization_id == connection.organization_id,
                AwsCustomerConnectionRow.version == expected_version,
            )
            .values(
                status=connection.status.value,
                version=connection.version,
                verified_at=connection.verified_at,
                verified_account_id=connection.verified_account_id,
            )
            .returning(AwsCustomerConnectionRow.id)
        )
        return result.scalar_one_or_none() is not None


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
