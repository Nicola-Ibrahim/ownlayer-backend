"""TaskIQ scheduler construction and entry point for the selected worker queue."""

from collections.abc import Sequence

from taskiq import TaskiqScheduler
from taskiq.abc import AsyncBroker
from taskiq.abc.schedule_source import ScheduleSource
from taskiq.schedule_sources import LabelScheduleSource

from worker.brokers import application_retry_schedule_source, broker_for_role
from worker.settings import WorkerRole, WorkerRuntimeSettings
from worker.tasks import load_task_modules


def make_scheduler(
    broker: AsyncBroker,
    additional_sources: Sequence[ScheduleSource] = (),
) -> TaskiqScheduler:
    return TaskiqScheduler(
        broker=broker,
        sources=[*additional_sources, LabelScheduleSource(broker)],
    )


_role = WorkerRuntimeSettings().role
load_task_modules(_role)
broker = broker_for_role(_role)
additional_sources = (application_retry_schedule_source,) if _role is WorkerRole.APPLICATION else ()
scheduler = make_scheduler(broker, additional_sources)
