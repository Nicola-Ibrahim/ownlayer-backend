"""Minimal Taskiq process composition root."""

import asyncio
from collections.abc import AsyncIterator, Sequence

from dishka import AsyncContainer, Provider, Scope, make_async_container, provide
from dishka.integrations.taskiq import TaskiqProvider
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend_settings import BackendSettings
from hub.application.environments.delete_instance import DeleteEnvironmentInstanceHandler
from hub.application.environments.maintenance import (
    CleanupPullRequestPreviewsHandler,
    ExpireEnvironmentInstancesHandler,
    SweepClosedPullRequestPreviewsHandler,
)
from hub.application.environments.process_preview_deployment import (
    ProcessPreviewDeploymentHandler,
    RecoverPreviewDeploymentsHandler,
)
from hub.application.interfaces.outbox import OutboxRecovery
from hub.application.interfaces.source_control import GitHubDeliveryProvider
from hub.domain.resources.target import InfrastructureTarget
from hub.infra.credentials_provider import ResourceCredentialProvider
from hub.infra.persistence.execution.environments import SqlAlchemyPreviewCleanupExecution
from hub.infra.persistence.outbox import SqlAlchemyTransactionalOutbox
from hub.infra.persistence.repositories.builds import SQLAlchemyBuildRepository
from hub.infra.persistence.repositories.connected_repository import (
    SQLAlchemyConnectedRepositoryRepository,
)
from hub.infra.persistence.repositories.deployments import SQLAlchemyDeploymentRepository
from hub.infra.persistence.repositories.environments import SQLAlchemyEnvironmentInstanceRepository
from hub.infra.persistence.repositories.resource import SQLAlchemyResourceRepository
from hub.infra.worker_provider import ResourceWorkerProvider
from shared.backend.providers import RuntimeContext
from shared.db.providers import DatabaseProvider, ExternalDatabase
from shared.db.settings import DatabaseSettings
from worker.settings import TaskiqSettings, WorkerBackendSettings


class WorkerExecutionProvider(Provider):
    """Compose short transactional application handlers for worker messages."""

    @provide(scope=Scope.REQUEST)
    async def delete_environment_instance_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
    ) -> AsyncIterator[DeleteEnvironmentInstanceHandler]:
        async with sessions() as session, session.begin():
            yield DeleteEnvironmentInstanceHandler(
                environments=SQLAlchemyEnvironmentInstanceRepository(session),
                builds=SQLAlchemyBuildRepository(session),
                resources=SQLAlchemyResourceRepository(session),
                deployments=SQLAlchemyDeploymentRepository(session),
                outbox=SqlAlchemyTransactionalOutbox(session),
            )

    @provide(scope=Scope.REQUEST)
    async def expire_environment_instances_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
    ) -> AsyncIterator[ExpireEnvironmentInstancesHandler]:
        async with sessions() as session, session.begin():
            environments = SQLAlchemyEnvironmentInstanceRepository(session)
            yield ExpireEnvironmentInstancesHandler(
                environments,
                DeleteEnvironmentInstanceHandler(
                    environments=environments,
                    builds=SQLAlchemyBuildRepository(session),
                    resources=SQLAlchemyResourceRepository(session),
                    deployments=SQLAlchemyDeploymentRepository(session),
                    outbox=SqlAlchemyTransactionalOutbox(session),
                ),
            )

    @provide(scope=Scope.REQUEST)
    async def cleanup_pull_request_previews_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
    ) -> AsyncIterator[CleanupPullRequestPreviewsHandler]:
        async with sessions() as session, session.begin():
            environments = SQLAlchemyEnvironmentInstanceRepository(session)
            yield CleanupPullRequestPreviewsHandler(
                SQLAlchemyConnectedRepositoryRepository(session),
                environments,
                DeleteEnvironmentInstanceHandler(
                    environments=environments,
                    builds=SQLAlchemyBuildRepository(session),
                    resources=SQLAlchemyResourceRepository(session),
                    deployments=SQLAlchemyDeploymentRepository(session),
                    outbox=SqlAlchemyTransactionalOutbox(session),
                ),
            )

    @provide(scope=Scope.REQUEST)
    def sweep_closed_pull_request_previews_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
        github: GitHubDeliveryProvider,
    ) -> SweepClosedPullRequestPreviewsHandler:
        return SweepClosedPullRequestPreviewsHandler(
            SqlAlchemyPreviewCleanupExecution(sessions),
            github,
        )

    @provide(scope=Scope.REQUEST)
    async def preview_deployment_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
        target: InfrastructureTarget,
    ) -> AsyncIterator[ProcessPreviewDeploymentHandler]:
        async with sessions() as session, session.begin():
            yield ProcessPreviewDeploymentHandler(
                builds=SQLAlchemyBuildRepository(session),
                deployments=SQLAlchemyDeploymentRepository(session),
                environments=SQLAlchemyEnvironmentInstanceRepository(session),
                outbox=SqlAlchemyTransactionalOutbox(session),
                target=target,
            )

    @provide(scope=Scope.REQUEST)
    async def recover_preview_deployments_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
        recovery: OutboxRecovery,
    ) -> AsyncIterator[RecoverPreviewDeploymentsHandler]:
        async with sessions() as session, session.begin():
            yield RecoverPreviewDeploymentsHandler(
                SQLAlchemyEnvironmentInstanceRepository(session), recovery
            )


def make_worker_container(
    backend_settings: BackendSettings | None = None,
    *,
    database_settings: DatabaseSettings | None = None,
    taskiq_settings: TaskiqSettings | None = None,
    engine: AsyncEngine | None = None,
    overrides: Sequence[Provider] = (),
) -> AsyncContainer:
    """Build only database, resource provisioning, recovery, and outbox services."""
    settings = backend_settings or WorkerBackendSettings()  # type: ignore[call-arg]
    database_config = database_settings or DatabaseSettings()  # type: ignore[call-arg]
    context: dict[type[object], object] = {
        BackendSettings: settings,
        DatabaseSettings: database_config,
        TaskiqSettings: taskiq_settings or TaskiqSettings(),  # type: ignore[call-arg]
        ExternalDatabase: ExternalDatabase(engine),
    }
    return make_async_container(
        RuntimeContext(),
        DatabaseProvider(),
        ResourceCredentialProvider(),
        ResourceWorkerProvider(),
        WorkerExecutionProvider(),
        TaskiqProvider(),
        *overrides,
        context=context,
        lock_factory=asyncio.Lock,
    )


async def start_worker(container: AsyncContainer) -> None:
    """Initialize lazy worker resources without connecting or applying migrations."""
    await container.get(AsyncEngine)


async def close_worker(container: AsyncContainer) -> None:
    await container.close()
