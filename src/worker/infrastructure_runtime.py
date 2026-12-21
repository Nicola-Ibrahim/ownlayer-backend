"""TaskIQ worker entry point for isolated customer infrastructure execution."""

from dishka.integrations.taskiq import setup_dishka
from taskiq import TaskiqEvents, TaskiqState

from worker.infrastructure_broker import broker
from worker.infrastructure_composition import (
    close_worker,
    make_infrastructure_worker_container,
    start_worker,
)
from worker.subscribers import infrastructure

_ = infrastructure
container = make_infrastructure_worker_container()
setup_dishka(container=container, broker=broker)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def start_runtime(_: TaskiqState) -> None:
    await start_worker(container)


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def close_runtime(_: TaskiqState) -> None:
    await close_worker(container)
