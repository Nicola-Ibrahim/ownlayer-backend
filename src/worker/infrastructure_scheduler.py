"""Scheduler for isolated customer infrastructure tasks."""

from worker.brokers import infrastructure_broker as broker
from worker.schedulers import make_scheduler
from worker.tasks import infrastructure

_ = infrastructure
scheduler = make_scheduler(broker)
