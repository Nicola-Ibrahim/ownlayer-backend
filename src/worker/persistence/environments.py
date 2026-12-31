"""Read preview candidates for provider checks without changing Backend state."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.source_control.connection import SourceControlProvider
from hub.infra.persistence.environments.models import EnvironmentInstanceRow
from hub.infra.persistence.source_control.models import (
    RepositoryRow,
    SourceControlConnectionRow,
)
from worker.jobs.deployments.maintenance import (
    EnvironmentCleanupCandidate,
    PreviewCleanupCandidate,
    PreviewCleanupExecution,
)
from worker.jobs.source_control.contracts import GitHubInstallation


class SQLAlchemyPreviewCleanupExecution(PreviewCleanupExecution):
    """Read candidate metadata for GitHub checks; cleanup writes go through Backend."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def list_candidates(
        self, *, after: UUID | None, limit: int
    ) -> tuple[PreviewCleanupCandidate, ...]:
        async with self._sessions() as session:
            statement = select(EnvironmentInstanceRow).where(
                EnvironmentInstanceRow.pull_request_number.is_not(None),
                EnvironmentInstanceRow.status.in_(
                    ("requested", "building", "preparing", "ready", "failed")
                ),
            )
            if after is not None:
                statement = statement.where(EnvironmentInstanceRow.id > after)
            rows = await session.scalars(
                statement.order_by(EnvironmentInstanceRow.id).limit(max(1, min(limit, 500)))
            )
            candidates: list[PreviewCleanupCandidate] = []
            for instance in rows:
                repository = None
                connection = None
                if instance.source_repository_id is not None:
                    repository = await session.scalar(
                        select(RepositoryRow).where(
                            RepositoryRow.project_id == instance.project_id,
                            RepositoryRow.id == instance.source_repository_id,
                        )
                    )
                    if repository is not None:
                        connection = await session.scalar(
                            select(SourceControlConnectionRow).where(
                                SourceControlConnectionRow.project_id == instance.project_id,
                                SourceControlConnectionRow.id == repository.connector_id,
                            )
                        )
                installation = None
                repository_slug = None
                if (
                    repository is not None
                    and repository.provider == SourceControlProvider.GITHUB.value
                    and connection is not None
                    and connection.connected
                    and connection.installation_id is not None
                ):
                    installation = GitHubInstallation(connection.installation_id)
                    repository_slug = repository.slug
                candidates.append(
                    PreviewCleanupCandidate(
                        environment_id=instance.id,
                        project_id=instance.project_id,
                        pull_request_number=instance.pull_request_number,
                        installation=installation,
                        repository_slug=repository_slug,
                    )
                )
            return tuple(candidates)

    async def pull_request_preview_instances(
        self, *, provider_repository_id: str, pull_request_number: int
    ) -> tuple[EnvironmentCleanupCandidate, ...]:
        async with self._sessions() as session:
            repositories = await session.scalars(
                select(RepositoryRow).where(
                    RepositoryRow.provider == SourceControlProvider.GITHUB.value,
                    RepositoryRow.provider_repository_id == provider_repository_id,
                )
            )
            candidates: list[EnvironmentCleanupCandidate] = []
            for repository in repositories:
                instances = await session.scalars(
                    select(EnvironmentInstanceRow)
                    .where(
                        EnvironmentInstanceRow.project_id == repository.project_id,
                        EnvironmentInstanceRow.source_repository_id == repository.id,
                        EnvironmentInstanceRow.pull_request_number == pull_request_number,
                        EnvironmentInstanceRow.status.in_(
                            ("requested", "building", "preparing", "ready", "failed")
                        ),
                    )
                    .order_by(EnvironmentInstanceRow.id)
                )
                candidates.extend(
                    EnvironmentCleanupCandidate(
                        environment_id=instance.id,
                        project_id=instance.project_id,
                    )
                    for instance in instances
                )
            return tuple(candidates)
