"""Persistence mapping and concurrency controls for project services."""

from typing import Literal
from uuid import UUID

from sqlalchemy import exists, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.services import ServiceRepository
from hub.application.shared.errors import ledger_unavailable
from hub.domain.services.active_release import ActiveServiceRelease
from hub.domain.services.service import Service
from hub.infra.persistence.deployment_mapping import (
    specification_from_data,
    specification_to_data,
)
from hub.infra.persistence.models.services import ActiveServiceReleaseRow, ServiceRow
from hub.infra.persistence.models.source_control import RepositoryAccessRow


class SQLAlchemyServiceRepository(ServiceRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_active_releases(
        self, *, project_id: UUID, service_ids: tuple[UUID, ...]
    ) -> tuple[ActiveServiceRelease, ...]:
        if not service_ids:
            return ()
        try:
            rows = await self._session.scalars(
                select(ActiveServiceReleaseRow)
                .where(
                    ActiveServiceReleaseRow.project_id == project_id,
                    ActiveServiceReleaseRow.service_id.in_(service_ids),
                )
                .order_by(
                    ActiveServiceReleaseRow.service_id,
                    ActiveServiceReleaseRow.environment_id,
                )
            )
            return tuple(
                ActiveServiceRelease(
                    project_id=row.project_id,
                    service_id=row.service_id,
                    environment_id=row.environment_id,
                    deployment_id=row.deployment_id,
                    activated_at=row.activated_at,
                    accepted_at=row.accepted_at,
                )
                for row in rows
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get(self, *, project_id: UUID, service_id: UUID) -> Service | None:
        try:
            row = await self._session.scalar(
                select(ServiceRow).where(
                    ServiceRow.project_id == project_id,
                    ServiceRow.id == service_id,
                )
            )
            return None if row is None else self._to_domain(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_for_update(self, *, project_id: UUID, service_id: UUID) -> Service | None:
        try:
            row = await self._session.scalar(
                select(ServiceRow)
                .where(
                    ServiceRow.project_id == project_id,
                    ServiceRow.id == service_id,
                )
                .with_for_update(read=True)
            )
            return None if row is None else self._to_domain(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def list(
        self,
        *,
        project_id: UUID,
        user_id: UUID,
        visibility: Literal["all", "assigned"],
        after: UUID | None = None,
        limit: int | None = None,
    ) -> tuple[Service, ...]:
        try:
            statement = select(ServiceRow).where(ServiceRow.project_id == project_id)
            if visibility == "assigned":
                statement = statement.where(
                    exists(
                        select(1).where(
                            RepositoryAccessRow.project_id == project_id,
                            RepositoryAccessRow.repository_id == ServiceRow.repository_id,
                            RepositoryAccessRow.user_id == user_id,
                        )
                    )
                )
            if after is not None:
                statement = statement.where(ServiceRow.id > after)
            if limit is None:
                statement = statement.order_by(ServiceRow.service_name, ServiceRow.id)
            else:
                statement = statement.order_by(ServiceRow.id).limit(limit)
            rows = await self._session.scalars(statement)
            return tuple(self._to_domain(row) for row in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def add(self, service: Service) -> bool:
        try:
            result = await self._session.execute(
                insert(ServiceRow)
                .values(
                    id=service.id,
                    project_id=service.project_id,
                    repository_id=service.source_repository_id,
                    service_name=service.specification.service_name,
                    configuration_revision=service.configuration_revision,
                    specification=specification_to_data(service.specification),
                )
                .on_conflict_do_nothing(
                    index_elements=[ServiceRow.project_id, ServiceRow.service_name]
                )
            )
            return bool(result.rowcount == 1)  # type: ignore[attr-defined]
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def save(self, service: Service, *, expected_revision: int) -> bool:
        try:
            if service.configuration_revision != expected_revision + 1:
                return False
            result = await self._session.execute(
                update(ServiceRow)
                .where(
                    ServiceRow.id == service.id,
                    ServiceRow.project_id == service.project_id,
                    ServiceRow.configuration_revision == expected_revision,
                    ~exists(
                        select(1).where(
                            ServiceRow.project_id == service.project_id,
                            ServiceRow.service_name == service.specification.service_name,
                            ServiceRow.id != service.id,
                        )
                    ),
                )
                .values(
                    repository_id=service.source_repository_id,
                    service_name=service.specification.service_name,
                    configuration_revision=service.configuration_revision,
                    specification=specification_to_data(service.specification),
                )
            )
            return bool(result.rowcount == 1)  # type: ignore[attr-defined]
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    @staticmethod
    def _to_domain(row: ServiceRow) -> Service:
        return Service(
            id=row.id,
            project_id=row.project_id,
            source_repository_id=row.repository_id,
            configuration_revision=row.configuration_revision,
            specification=specification_from_data(row.specification),
        )
