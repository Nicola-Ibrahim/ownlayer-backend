"""Minimal Taskiq process composition root."""

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence

from dishka import AsyncContainer, Provider, Scope, from_context, make_async_container, provide
from dishka.integrations.taskiq import TaskiqProvider
from sqlalchemy.ext.asyncio import AsyncEngine

from shared.db.external import ExternalDatabase
from shared.db.settings import DatabaseSettings
from shared.outbox import model as _outbox_models
from worker.backend_client import BackendClient
from worker.dependencies import (
    ApplicationWorkerProvider,
    InfrastructureWorkerProvider,
    ResourceWorkerProvider,
    WorkerExecutionProvider,
)
from worker.jobs.servers.configure import (
    ConfigureServerJob,
)
from worker.jobs.servers.verify import (
    VerifyServerJob,
)
from worker.jobs.terraform.execute import ExecuteTerraformJob
from worker.persistence.database_provider import WorkerDatabaseProvider
from worker.settings import (
    TaskiqSettings,
    WorkerRole,
    WorkerRuntimeSettings,
    WorkerSettings,
)


class WorkerRuntimeContext(Provider):
    """Expose only Worker-owned settings and technical process resources."""

    settings = from_context(WorkerSettings, scope=Scope.APP)
    database_settings = from_context(DatabaseSettings, scope=Scope.APP)
    taskiq_settings = from_context(TaskiqSettings, scope=Scope.APP)
    external_database = from_context(ExternalDatabase, scope=Scope.APP)


class BackendHttpProvider(Provider):
    @provide(scope=Scope.APP)
    async def backend_client(self, settings: WorkerSettings) -> AsyncIterator[BackendClient | None]:
        if settings.backend_internal_url is None or settings.backend_internal_token is None:
            yield None
            return
        client = BackendClient(settings.backend_internal_url, settings.backend_internal_token)
        try:
            yield client
        finally:
            await client.aclose()


def make_worker_container(
    worker_settings: WorkerSettings | None = None,
    *,
    role: WorkerRole | None = None,
    database_settings: DatabaseSettings | None = None,
    taskiq_settings: TaskiqSettings | None = None,
    engine: AsyncEngine | None = None,
    overrides: Sequence[Provider] = (),
) -> AsyncContainer:
    """Compose dependencies for one independently configured worker role."""
    # Register the Worker outbox table in its technical metadata.
    _ = _outbox_models
    selected_role = role or WorkerRuntimeSettings().role
    database_config = database_settings or DatabaseSettings()  # type: ignore[call-arg]
    context: dict[type[object], object] = {
        DatabaseSettings: database_config,
        TaskiqSettings: taskiq_settings or TaskiqSettings(),
        WorkerSettings: worker_settings or WorkerSettings(),
        ExternalDatabase: ExternalDatabase(engine),
    }
    if selected_role is WorkerRole.APPLICATION:
        providers: list[Provider] = [
            ApplicationWorkerProvider(),
            WorkerExecutionProvider(),
        ]
    else:
        providers = [InfrastructureWorkerProvider(), ResourceWorkerProvider()]
    return make_execution_container(
        providers,
        context,
        overrides=overrides,
    )


async def validate_worker_startup(container: AsyncContainer) -> None:
    """Fail startup when enabled infrastructure work has no executable handler."""
    settings = await container.get(WorkerSettings)
    async with container() as request_container:
        verification_handler = await request_container.get(VerifyServerJob | None)
        configuration_handler = await request_container.get(ConfigureServerJob | None)
        terraform_handler = await request_container.get(ExecuteTerraformJob | None)
    if settings.customer_server_execution_enabled and configuration_handler is None:
        raise RuntimeError("Customer server execution was enabled but has no handler")
    if settings.server_verification_enabled and verification_handler is None:
        raise RuntimeError("Independent server verification was enabled but has no handler")
    if settings.terraform_execution_enabled and terraform_handler is None:
        raise RuntimeError("Customer Terraform execution was enabled but has no handler")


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
    if WorkerSettings not in context:
        context[WorkerSettings] = WorkerSettings()
    if TaskiqSettings not in context:
        context[TaskiqSettings] = TaskiqSettings()
    if ExternalDatabase not in context:
        context[ExternalDatabase] = ExternalDatabase()
    return make_async_container(
        WorkerRuntimeContext(),
        BackendHttpProvider(),
        WorkerDatabaseProvider(),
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
