"""Minimal Taskiq process composition root."""

import asyncio
from collections.abc import Mapping, Sequence

from dishka import AsyncContainer, Provider, make_async_container
from dishka.integrations.taskiq import TaskiqProvider
from sqlalchemy.ext.asyncio import AsyncEngine

from backend_settings import BackendSettings
from hub.infra.credentials_provider import ResourceCredentialProvider
from identity.infra.persistence.models import user as _identity_user_models
from shared.backend.providers import RuntimeContext
from shared.db.providers import DatabaseProvider, ExternalDatabase
from shared.db.settings import DatabaseSettings
from worker.providers import ApplicationWorkerProvider, WorkerExecutionProvider
from worker.settings import TaskiqSettings, WorkerBackendSettings


def make_worker_container(
    backend_settings: BackendSettings | None = None,
    *,
    database_settings: DatabaseSettings | None = None,
    taskiq_settings: TaskiqSettings | None = None,
    engine: AsyncEngine | None = None,
    overrides: Sequence[Provider] = (),
) -> AsyncContainer:
    """Build only database, resource provisioning, recovery, and outbox services."""
    # Hub ORM tables have foreign keys into Identity's users table; register it
    # in this process before SQLAlchemy configures the shared mapper registry.
    _ = _identity_user_models
    settings = backend_settings or WorkerBackendSettings()  # type: ignore[call-arg]
    database_config = database_settings or DatabaseSettings()  # type: ignore[call-arg]
    context: dict[type[object], object] = {
        BackendSettings: settings,
        DatabaseSettings: database_config,
        TaskiqSettings: taskiq_settings or TaskiqSettings(),  # type: ignore[call-arg]
        ExternalDatabase: ExternalDatabase(engine),
    }
    return make_execution_container(
        (
            ResourceCredentialProvider(),
            ApplicationWorkerProvider(),
            WorkerExecutionProvider(),
        ),
        context,
        overrides=overrides,
    )


def make_execution_container(
    providers: Sequence[Provider],
    process_context: Mapping[type[object], object],
    *,
    overrides: Sequence[Provider] = (),
) -> AsyncContainer:
    """Share database and Taskiq wiring across independently configured worker pools."""
    context = dict(process_context)
    if DatabaseSettings not in context:
        context[DatabaseSettings] = DatabaseSettings()  # type: ignore[call-arg]
    if TaskiqSettings not in context:
        context[TaskiqSettings] = TaskiqSettings()  # type: ignore[call-arg]
    if ExternalDatabase not in context:
        context[ExternalDatabase] = ExternalDatabase()
    return make_async_container(
        RuntimeContext(),
        DatabaseProvider(),
        *providers,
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
