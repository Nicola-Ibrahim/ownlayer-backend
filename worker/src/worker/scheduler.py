"""TaskIQ scheduler construction and entry point for the selected worker queue."""

from taskiq import TaskiqScheduler
from taskiq.abc import AsyncBroker
from taskiq.schedule_sources import LabelScheduleSource

from worker.brokers import broker_for_role
from worker.settings import WorkerRuntimeSettings
from worker.tasks import load_task_modules


def make_scheduler(
    broker: AsyncBroker,
) -> TaskiqScheduler:
    return TaskiqScheduler(
        broker=broker,
        sources=[LabelScheduleSource(broker)],
    )


_role = WorkerRuntimeSettings().role
load_task_modules(_role)
broker = broker_for_role(_role)
scheduler = make_scheduler(broker)
