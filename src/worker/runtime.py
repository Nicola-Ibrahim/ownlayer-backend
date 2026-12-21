"""TaskIQ worker entry point for application execution subscribers."""

from dishka.integrations.taskiq import setup_dishka
from taskiq import TaskiqEvents, TaskiqState

from worker.broker import broker
from worker.composition import close_worker, make_worker_container, start_worker
from worker.subscribers import builds, deployments, environments, resources, source_control

_ = builds, deployments, environments, resources, source_control
container = make_worker_container()
setup_dishka(container=container, broker=broker)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def start_runtime(_: TaskiqState) -> None:
    await start_worker(container)


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def close_runtime(_: TaskiqState) -> None:
    await close_worker(container)
