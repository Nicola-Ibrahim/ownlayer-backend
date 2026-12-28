"""Persistence mapping and optimistic concurrency for onboarding aggregates."""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.domain.hosting.onboarding import ProjectOnboarding
from shared.infra.persistence.hub.onboarding.mapping import onboarding_from_row, onboarding_values
from shared.infra.persistence.hub.onboarding.models import ProjectOnboardingRow


class SQLAlchemyProjectOnboardingRepository(ProjectOnboardingRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, *, project_id: UUID) -> ProjectOnboarding | None:
        row = await self._session.scalar(
            select(ProjectOnboardingRow).where(ProjectOnboardingRow.project_id == project_id)
        )
        return None if row is None else onboarding_from_row(row)

    async def get_for_update(self, *, project_id: UUID) -> ProjectOnboarding | None:
        row = await self._session.scalar(
            select(ProjectOnboardingRow)
            .where(ProjectOnboardingRow.project_id == project_id)
            .with_for_update()
        )
        return None if row is None else onboarding_from_row(row)

    async def add(self, onboarding: ProjectOnboarding) -> bool:
        result = await self._session.execute(
            insert(ProjectOnboardingRow)
            .values(**onboarding_values(onboarding))
            .on_conflict_do_nothing(index_elements=[ProjectOnboardingRow.project_id])
            .returning(ProjectOnboardingRow.project_id)
        )
        return result.scalar_one_or_none() is not None

    async def save(self, onboarding: ProjectOnboarding, *, expected_revision: int) -> bool:
        if onboarding.revision != expected_revision + 1:
            return False
        result = await self._session.execute(
            update(ProjectOnboardingRow)
            .where(
                ProjectOnboardingRow.project_id == onboarding.project_id,
                ProjectOnboardingRow.revision == expected_revision,
            )
            .values(**onboarding_values(onboarding))
            .returning(ProjectOnboardingRow.project_id)
        )
        return result.scalar_one_or_none() is not None
