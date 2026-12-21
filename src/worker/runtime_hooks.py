"""Shared Taskiq startup and shutdown for each isolated execution pool."""

from collections.abc import Awaitable, Callable

from dishka import AsyncContainer
from dishka.integrations.taskiq import setup_dishka
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import TaskiqEvents, TaskiqState
from taskiq.abc import AsyncBroker

from worker.composition import close_worker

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
