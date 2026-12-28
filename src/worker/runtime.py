"""TaskIQ worker startup, shutdown and entry point for an isolated worker role."""

from collections.abc import Awaitable, Callable

from dishka import AsyncContainer
from dishka.integrations.taskiq import setup_dishka
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import TaskiqEvents, TaskiqState
from taskiq.abc import AsyncBroker

from worker.brokers import broker_for_role
from worker.composition import close_worker, make_worker_container, validate_worker_startup
from worker.settings import WorkerRole, WorkerRuntimeSettings
from worker.tasks import load_task_modules

WorkerStartup = Callable[[AsyncContainer], Awaitable[None]]


def bind_worker_runtime(
    broker: AsyncBroker,
    container: AsyncContainer,
    *,
    on_startup: WorkerStartup | None = None,
) -> None:
    setup_dishka(container=container, broker=broker)

    @broker.on_event(TaskiqEvents.WORKER_STARTUP)
    async def start_runtime(_: TaskiqState) -> None:
        await container.get(AsyncEngine)
        if on_startup is not None:
            await on_startup(container)

    @broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
    async def close_runtime(_: TaskiqState) -> None:
        await close_worker(container)


_role = WorkerRuntimeSettings().role
load_task_modules(_role)
broker = broker_for_role(_role)
container = make_worker_container(role=_role)
bind_worker_runtime(
    broker,
    container,
    on_startup=validate_worker_startup if _role is WorkerRole.PROVISIONING else None,
)
