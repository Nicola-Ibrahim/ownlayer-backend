"""SQLAlchemy persistence and read projections for projects."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.projects import (
    ProjectRepository,
)
from hub.application.projects.get_project import (
    GetProjectReader,
    GetProjectResult,
    ProjectEnvironmentResult,
)
from hub.application.projects.list_projects import (
    ListProjectsReader,
    ListProjectsResult,
)
from hub.application.shared.errors import ledger_unavailable
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.projects.project import Project, ProjectName
from hub.infra.persistence.models.organizations import (
    OrganizationMembershipRow,
    OrganizationRow,
)
from hub.infra.persistence.models.project import (
    ProjectEnvironmentRow,
    ProjectMembershipRow,
    ProjectRow,
)


class SQLAlchemyProjectRepository(ProjectRepository, GetProjectReader, ListProjectsReader):
    """Persist and reconstruct project state on the caller-owned transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_registration(self, organization_id: UUID, project_name: str) -> None:
        """Serialize creation for the tenant-scoped project name in this transaction."""
        await self._session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(f"{organization_id}:{project_name}", 0)
                )
            )
        )

    async def get(self, project_id: UUID) -> Project | None:
        try:
            row = await self._session.get(ProjectRow, project_id)
            if row is None:
                return None
            environments = await self._session.scalars(
                select(ProjectEnvironmentRow)
                .where(ProjectEnvironmentRow.project_id == project_id)
                .order_by(ProjectEnvironmentRow.name, ProjectEnvironmentRow.id)
            )
            return Project(
                row.id,
                row.organization_id,
                ProjectName(row.name),
                tuple(
                    Environment(
                        item.id,
                        project_id,
                        EnvironmentName(item.name),
                        item.maximum_lifetime_seconds,
                        EnvironmentLifetime(item.lifetime),
                        item.customer_server_id,
                        EnvironmentDomain(item.domain) if item.domain is not None else None,
                    )
                    for item in environments
                ),
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_by_name(self, organization_id: UUID, project_name: str) -> Project | None:
        try:
            row = await self._session.scalar(
                select(ProjectRow)
                .where(
                    ProjectRow.organization_id == organization_id,
                    ProjectRow.name == project_name,
                )
                .with_for_update()
            )
            return None if row is None else await self.get(row.id)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def count_for_organization(self, organization_id: UUID) -> int:
        try:
            count = await self._session.scalar(
                select(func.count())
                .select_from(ProjectRow)
                .where(ProjectRow.organization_id == organization_id)
            )
            return int(count or 0)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def lock_environment_definition(self, *, project_id: UUID, environment_id: UUID) -> None:
        try:
            await self._session.execute(
                select(ProjectEnvironmentRow.id)
                .where(
                    ProjectEnvironmentRow.project_id == project_id,
                    ProjectEnvironmentRow.id == environment_id,
                )
                .with_for_update()
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def lock_environment_name(self, *, project_id: UUID, name: str) -> None:
        try:
            lock_key = f"project-environment:{project_id}:{name}"
            await self._session.execute(
                select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0)))
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def add(self, project: Project) -> None:
        try:
            self._session.add(self._project_row(project))
            await self._session.flush()
            self._session.add_all(self._environment_rows(project))
            await self._session.flush()
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def save(self, project: Project) -> bool:
        try:
            row = await self._session.get(ProjectRow, project.id, with_for_update=True)
            if row is None or row.organization_id != project.organization_id:
                return False
            row.name = project.name.value
            existing_environments = tuple(
                await self._session.scalars(
                    select(ProjectEnvironmentRow)
                    .where(ProjectEnvironmentRow.project_id == project.id)
                    .with_for_update()
                )
            )
            existing_by_id = {item.id: item for item in existing_environments}
            desired_ids = {environment.id for environment in project.environments}
            for environment in project.environments:
                existing = existing_by_id.get(environment.id)
                if existing is None:
                    self._session.add(
                        ProjectEnvironmentRow(
                            id=environment.id,
                            organization_id=project.organization_id,
                            project_id=project.id,
                            name=environment.name.value,
                            lifetime=environment.lifetime.value,
                            maximum_lifetime_seconds=environment.maximum_lifetime_seconds,
                            customer_server_id=environment.customer_server_id,
                            domain=environment.domain.value if environment.domain else None,
                        )
                    )
                else:
                    existing.name = environment.name.value
                    existing.lifetime = environment.lifetime.value
                    existing.maximum_lifetime_seconds = environment.maximum_lifetime_seconds
                    existing.customer_server_id = environment.customer_server_id
                    existing.domain = environment.domain.value if environment.domain else None
            for existing in existing_environments:
                if existing.id not in desired_ids:
                    await self._session.delete(existing)
            await self._session.flush()
            return True
        except IntegrityError as error:
            raise ledger_unavailable() from error
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_project(self, project_id: UUID) -> GetProjectResult | None:
        try:
            return await self._project_details(project_id)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def list_projects(
        self, user_id: UUID, *, after: UUID | None, limit: int
    ) -> ListProjectsResult:
        try:
            eligible = (
                select(ProjectRow.id)
                .join(ProjectMembershipRow, ProjectMembershipRow.project_id == ProjectRow.id)
                .join(
                    OrganizationMembershipRow,
                    (OrganizationMembershipRow.organization_id == ProjectRow.organization_id)
                    & (OrganizationMembershipRow.user_id == ProjectMembershipRow.user_id),
                )
                .outerjoin(
                    ProjectEnvironmentRow,
                    ProjectEnvironmentRow.project_id == ProjectRow.id,
                )
                .where(
                    ProjectMembershipRow.user_id == user_id,
                    OrganizationMembershipRow.active.is_(True),
                    ProjectRow.organization_id.in_(
                        select(OrganizationRow.id).where(OrganizationRow.active.is_(True))
                    ),
                )
            )
            if after is not None:
                eligible = eligible.where(ProjectRow.id > after)
            project_ids = tuple(
                await self._session.scalars(eligible.order_by(ProjectRow.id).limit(limit + 1))
            )
            has_more = len(project_ids) > limit
            page_ids = project_ids[:limit]
            rows = await self._session.execute(
                select(ProjectRow, ProjectEnvironmentRow)
                .outerjoin(
                    ProjectEnvironmentRow,
                    ProjectEnvironmentRow.project_id == ProjectRow.id,
                )
                .where(ProjectRow.id.in_(page_ids))
                .order_by(ProjectRow.id, ProjectEnvironmentRow.id)
            )
            grouped: dict[UUID, tuple[ProjectRow, list[ProjectEnvironmentResult]]] = {}
            for project, environment in rows:
                details = grouped.setdefault(project.id, (project, []))
                if environment is not None:
                    details[1].append(
                        ProjectEnvironmentResult(
                            id=environment.id,
                            name=environment.name,
                            lifetime=environment.lifetime,
                            maximum_lifetime_seconds=environment.maximum_lifetime_seconds,
                            customer_server_id=environment.customer_server_id,
                            domain=environment.domain,
                        )
                    )
            return ListProjectsResult(
                items=tuple(
                    GetProjectResult(
                        project_id=project.id,
                        organization_id=project.organization_id,
                        name=project.name,
                        environments=tuple(environments),
                    )
                    for project, environments in grouped.values()
                ),
                has_more=has_more,
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    @staticmethod
    def _project_row(project: Project) -> ProjectRow:
        return ProjectRow(
            id=project.id,
            organization_id=project.organization_id,
            name=project.name.value,
        )

    @staticmethod
    def _environment_rows(project: Project) -> list[ProjectEnvironmentRow]:
        return [
            ProjectEnvironmentRow(
                id=environment.id,
                organization_id=project.organization_id,
                project_id=project.id,
                name=environment.name.value,
                lifetime=environment.lifetime.value,
                maximum_lifetime_seconds=environment.maximum_lifetime_seconds,
                customer_server_id=environment.customer_server_id,
                domain=environment.domain.value if environment.domain else None,
            )
            for environment in project.environments
        ]

    async def _project_details(self, project_id: UUID) -> GetProjectResult | None:
        row = await self._session.get(ProjectRow, project_id)
        if row is None:
            return None
        environments = await self._session.scalars(
            select(ProjectEnvironmentRow)
            .where(ProjectEnvironmentRow.project_id == project_id)
            .order_by(ProjectEnvironmentRow.name, ProjectEnvironmentRow.id)
        )
        return GetProjectResult(
            project_id=row.id,
            organization_id=row.organization_id,
            name=row.name,
            environments=tuple(
                ProjectEnvironmentResult(
                    id=item.id,
                    name=item.name,
                    lifetime=item.lifetime,
                    maximum_lifetime_seconds=item.maximum_lifetime_seconds,
                    customer_server_id=item.customer_server_id,
                    domain=item.domain,
                )
                for item in environments
            ),
        )
