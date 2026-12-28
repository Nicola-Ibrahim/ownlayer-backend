"""Short transaction adapters for environment cleanup execution."""

from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.environments.delete_instance import (
    DeleteEnvironmentInstanceCommand,
    DeleteEnvironmentInstanceHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)
from hub.infra.persistence.delivery.builds import SQLAlchemyBuildRepository
from hub.infra.persistence.delivery.deployments import SQLAlchemyDeploymentRepository
from hub.infra.persistence.environments.repository import (
    SQLAlchemyEnvironmentInstanceRepository,
)
from hub.infra.persistence.resources.repository import SQLAlchemyResourceRepository
from hub.infra.persistence.source_control.connections import (
    SQLAlchemySourceControlQueries,
)
from hub.infra.persistence.source_control.repositories import (
    SQLAlchemyConnectedRepositoryStore,
)
from worker.jobs.deployments.maintenance import (
    EnvironmentCleanupCandidate,
    PreviewCleanupCandidate,
    PreviewCleanupExecution,
)
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.persistence.outbox import WorkerTransactionalOutbox


class SQLAlchemyPreviewCleanupExecution(PreviewCleanupExecution):
    """Load detached GitHub work and persist each cleanup request independently."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def list_candidates(
        self, *, after: UUID | None, limit: int
    ) -> tuple[PreviewCleanupCandidate, ...]:
        async with self._sessions() as session:
            previews = await SQLAlchemyEnvironmentInstanceRepository(session).preview_instances(
                after=after,
                limit=limit,
            )
            candidates: list[PreviewCleanupCandidate] = []
            for instance in previews:
                access = None
                if instance.source_repository_id is not None and (
                    instance.pull_request_number is not None
                ):
                    try:
                        access = await get_repository_provider_access(
                            SQLAlchemySourceControlQueries(session),
                            project_id=instance.project_id,
                            repository_id=instance.source_repository_id,
                        )
                    except HubApplicationError:
                        pass
                candidates.append(
                    PreviewCleanupCandidate(
                        environment_id=instance.id,
                        project_id=instance.project_id,
                        pull_request_number=instance.pull_request_number,
                        installation=(
                            None
                            if access is None
                            else GitHubInstallation(access.installation.installation_id)
                        ),
                        repository_slug=None if access is None else access.slug,
                    )
                )
            return tuple(candidates)

    async def expired_instances(
        self, *, now: datetime | None, limit: int
    ) -> tuple[tuple[UUID, UUID], ...]:
        async with self._sessions() as session:
            environments = SQLAlchemyEnvironmentInstanceRepository(session)
            effective_now = now if now is not None else await environments.current_time()
            return await environments.expired(now=effective_now, limit=limit)

    async def pull_request_preview_instances(
        self, *, provider_repository_id: str, pull_request_number: int
    ) -> tuple[EnvironmentCleanupCandidate, ...]:
        async with self._sessions() as session:
            repositories = await SQLAlchemyConnectedRepositoryStore(
                session
            ).find_repositories_by_provider_id(provider_repository_id=provider_repository_id)
            environments = SQLAlchemyEnvironmentInstanceRepository(session)
            candidates: list[EnvironmentCleanupCandidate] = []
            for repository in repositories:
                instances = await environments.preview_instances_for_pull_request(
                    project_id=repository.project_id,
                    repository_id=repository.id,
                    pull_request_number=pull_request_number,
                )
                candidates.extend(
                    EnvironmentCleanupCandidate(
                        environment_id=instance.id,
                        project_id=instance.project_id,
                    )
                    for instance in instances
                )
            return tuple(candidates)

    async def request_cleanup(self, *, project_id: UUID, environment_id: UUID) -> None:
        async with self._sessions() as session, session.begin():
            await DeleteEnvironmentInstanceHandler(
                environments=SQLAlchemyEnvironmentInstanceRepository(session),
                builds=SQLAlchemyBuildRepository(session),
                resources=SQLAlchemyResourceRepository(session),
                deployments=SQLAlchemyDeploymentRepository(session),
                outbox=WorkerTransactionalOutbox(session),
            ).execute(
                DeleteEnvironmentInstanceCommand(
                    project_id=project_id,
                    instance_id=environment_id,
                )
            )
