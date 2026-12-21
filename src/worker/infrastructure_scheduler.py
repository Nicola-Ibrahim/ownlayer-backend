"""Scheduler for isolated customer infrastructure subscribers."""

from taskiq import TaskiqScheduler
from taskiq.schedule_sources import LabelScheduleSource

from worker.infrastructure_broker import broker
from worker.subscribers import infrastructure

_ = infrastructure
scheduler = TaskiqScheduler(broker=broker, sources=[LabelScheduleSource(broker)])
