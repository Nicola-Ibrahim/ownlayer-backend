"""Minimal Taskiq process composition root."""

import asyncio
from collections.abc import Mapping, Sequence

from dishka import AsyncContainer, Provider, make_async_container
from dishka.integrations.taskiq import TaskiqProvider
from sqlalchemy.ext.asyncio import AsyncEngine

from backend_settings import BackendSettings
from shared.db.providers import DatabaseProvider, ExternalDatabase
from shared.db.settings import DatabaseSettings
from shared.outbox import model as _outbox_models
from shared.runtime import RuntimeContext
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
from worker.settings import (
    InfrastructureWorkerSettings,
    ServerVerificationWorkerSettings,
    TaskiqSettings,
    WorkerBackendSettings,
    WorkerRole,
    WorkerRuntimeSettings,
)


def make_worker_container(
    backend_settings: WorkerBackendSettings | None = None,
    *,
    role: WorkerRole | None = None,
    infrastructure_settings: InfrastructureWorkerSettings | None = None,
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
        ServerVerificationWorkerSettings: ServerVerificationWorkerSettings(),
        ExternalDatabase: ExternalDatabase(engine),
    }
    if selected_role is WorkerRole.APPLICATION:
        context[BackendSettings] = backend_settings or WorkerBackendSettings()  # type: ignore[call-arg]
        providers: list[Provider] = [
            ApplicationWorkerProvider(),
            WorkerExecutionProvider(),
        ]
    else:
        context[BackendSettings] = backend_settings or WorkerBackendSettings()  # type: ignore[call-arg]
        context[InfrastructureWorkerSettings] = infrastructure_settings or (
            InfrastructureWorkerSettings()
        )
        providers = [InfrastructureWorkerProvider(), ResourceWorkerProvider()]
    return make_execution_container(
        providers,
        context,
        overrides=overrides,
    )


async def validate_worker_startup(container: AsyncContainer) -> None:
    """Fail startup when enabled infrastructure work has no executable handler."""
    settings = await container.get(InfrastructureWorkerSettings)
    verification_settings = await container.get(ServerVerificationWorkerSettings)
    async with container() as request_container:
        verification_handler = await request_container.get(VerifyServerJob | None)
        configuration_handler = await request_container.get(ConfigureServerJob | None)
        terraform_handler = await request_container.get(ExecuteTerraformJob | None)
    if settings.customer_server_execution_enabled and configuration_handler is None:
        raise RuntimeError("Customer server execution was enabled but has no handler")
    if verification_settings.enabled and verification_handler is None:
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
    if TaskiqSettings not in context:
        context[TaskiqSettings] = TaskiqSettings()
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
