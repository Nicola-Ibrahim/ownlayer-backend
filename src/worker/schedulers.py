"""Taskiq scheduler construction shared by isolated broker pools."""

from collections.abc import Sequence

from taskiq import TaskiqScheduler
from taskiq.abc import AsyncBroker
from taskiq.abc.schedule_source import ScheduleSource
from taskiq.schedule_sources import LabelScheduleSource


def make_scheduler(
    broker: AsyncBroker,
    additional_sources: Sequence[ScheduleSource] = (),
) -> TaskiqScheduler:
    return TaskiqScheduler(
        broker=broker,
        sources=[*additional_sources, LabelScheduleSource(broker)],
    )
