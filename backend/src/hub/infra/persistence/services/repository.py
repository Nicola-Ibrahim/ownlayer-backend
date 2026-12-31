"""Persistence mapping and concurrency controls for project services."""

from typing import Literal
from uuid import UUID

from sqlalchemy import exists, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.services import ServiceRepository
from hub.domain.services.active_release import ActiveServiceRelease
from hub.domain.services.service import Service
from hub.infra.persistence.delivery.mapping import (
    specification_from_data,
    specification_to_data,
)
from hub.infra.persistence.services.models import ActiveServiceReleaseRow, ServiceRow
from hub.infra.persistence.source_control.models import RepositoryAccessRow


class SQLAlchemyServiceRepository(ServiceRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_active_releases(
        self, *, project_id: UUID, service_ids: tuple[UUID, ...]
    ) -> tuple[ActiveServiceRelease, ...]:
        if not service_ids:
            return ()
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

    async def activate_release(self, release: ActiveServiceRelease) -> bool:
        statement = insert(ActiveServiceReleaseRow).values(
            project_id=release.project_id,
            service_id=release.service_id,
            environment_id=release.environment_id,
            deployment_id=release.deployment_id,
            activated_at=release.activated_at,
            accepted_at=release.accepted_at,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[
                ActiveServiceReleaseRow.project_id,
                ActiveServiceReleaseRow.service_id,
                ActiveServiceReleaseRow.environment_id,
            ],
            set_={
                "deployment_id": statement.excluded.deployment_id,
                "activated_at": statement.excluded.activated_at,
                "accepted_at": statement.excluded.accepted_at,
            },
            where=ActiveServiceReleaseRow.accepted_at < statement.excluded.accepted_at,
        )
        result = await self._session.execute(statement)
        return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    async def get(self, *, project_id: UUID, service_id: UUID) -> Service | None:
        row = await self._session.scalar(
            select(ServiceRow).where(
                ServiceRow.project_id == project_id,
                ServiceRow.id == service_id,
            )
        )
        return None if row is None else self._to_domain(row)

    async def get_for_update(self, *, project_id: UUID, service_id: UUID) -> Service | None:
        row = await self._session.scalar(
            select(ServiceRow)
            .where(
                ServiceRow.project_id == project_id,
                ServiceRow.id == service_id,
            )
            .with_for_update(read=True)
        )
        return None if row is None else self._to_domain(row)

    async def list(
        self,
        *,
        project_id: UUID,
        user_id: UUID,
        visibility: Literal["all", "assigned"],
        after: UUID | None = None,
        limit: int | None = None,
    ) -> tuple[Service, ...]:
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

    async def add(self, service: Service) -> bool:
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
            .on_conflict_do_nothing(index_elements=[ServiceRow.project_id, ServiceRow.service_name])
        )
        return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    async def save(self, service: Service, *, expected_revision: int) -> bool:
        if service.configuration_revision != expected_revision + 1:
            return False
        try:
            async with self._session.begin_nested():
                result = await self._session.execute(
                    update(ServiceRow)
                    .where(
                        ServiceRow.id == service.id,
                        ServiceRow.project_id == service.project_id,
                        ServiceRow.configuration_revision == expected_revision,
                    )
                    .values(
                        repository_id=service.source_repository_id,
                        service_name=service.specification.service_name,
                        configuration_revision=service.configuration_revision,
                        specification=specification_to_data(service.specification),
                    )
                )
        except IntegrityError as error:
            diagnostic = getattr(error.orig, "diag", None)
            if getattr(diagnostic, "constraint_name", None) == "uq_service_project_name":
                return False
            raise
        return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    @staticmethod
    def _to_domain(row: ServiceRow) -> Service:
        return Service(
            id=row.id,
            project_id=row.project_id,
            source_repository_id=row.repository_id,
            configuration_revision=row.configuration_revision,
            specification=specification_from_data(row.specification),
        )
