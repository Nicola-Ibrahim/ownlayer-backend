"""Scheduler for isolated customer infrastructure subscribers."""

from worker.brokers import infrastructure_broker as broker
from worker.schedulers import make_scheduler
from worker.subscribers import infrastructure

_ = infrastructure
scheduler = make_scheduler(broker)
