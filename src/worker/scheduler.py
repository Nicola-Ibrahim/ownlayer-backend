"""Scheduler for non-infrastructure application subscribers."""

from worker.brokers import application_broker as broker
from worker.brokers import application_retry_schedule_source
from worker.schedulers import make_scheduler
from worker.subscribers import builds, deployments, environments, resources, source_control

_ = builds, deployments, environments, resources, source_control
scheduler = make_scheduler(broker, (application_retry_schedule_source,))
