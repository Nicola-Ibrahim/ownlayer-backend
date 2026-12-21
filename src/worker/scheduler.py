"""Scheduler for non-infrastructure application subscribers."""

from taskiq import TaskiqScheduler
from taskiq.schedule_sources import LabelScheduleSource

from worker.broker import broker, retry_schedule_source
from worker.subscribers import builds, deployments, environments, resources, source_control

_ = builds, deployments, environments, resources, source_control
scheduler = TaskiqScheduler(
    broker=broker, sources=[retry_schedule_source, LabelScheduleSource(broker)]
)
