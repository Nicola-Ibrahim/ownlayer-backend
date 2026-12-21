"""Short transaction adapters for environment cleanup execution."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.environments.delete_instance import (
    DeleteEnvironmentInstanceCommand,
    DeleteEnvironmentInstanceHandler,
)
from hub.application.environments.maintenance import (
    PreviewCleanupCandidate,
    PreviewCleanupExecution,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.queries import (
    get_repository_provider_access,
)
from hub.infra.persistence.outbox import SqlAlchemyTransactionalOutbox
from hub.infra.persistence.repositories.builds import SQLAlchemyBuildRepository
from hub.infra.persistence.repositories.deployments import SQLAlchemyDeploymentRepository
from hub.infra.persistence.repositories.environments import (
    SQLAlchemyEnvironmentInstanceRepository,
)
from hub.infra.persistence.repositories.resource import SQLAlchemyResourceRepository
from hub.infra.persistence.repositories.source_control_connection import (
    SQLAlchemySourceControlQueries,
)


class SqlAlchemyPreviewCleanupExecution(PreviewCleanupExecution):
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
                        installation=None if access is None else access.installation,
                        repository_slug=None if access is None else access.slug,
                    )
                )
            return tuple(candidates)

    async def request_cleanup(self, *, project_id: UUID, environment_id: UUID) -> None:
        async with self._sessions() as session, session.begin():
            await DeleteEnvironmentInstanceHandler(
                environments=SQLAlchemyEnvironmentInstanceRepository(session),
                builds=SQLAlchemyBuildRepository(session),
                resources=SQLAlchemyResourceRepository(session),
                deployments=SQLAlchemyDeploymentRepository(session),
                outbox=SqlAlchemyTransactionalOutbox(session),
            ).execute(
                DeleteEnvironmentInstanceCommand(
                    project_id=project_id,
                    instance_id=environment_id,
                )
            )
