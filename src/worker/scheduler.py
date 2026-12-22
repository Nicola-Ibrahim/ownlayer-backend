"""Scheduler entry point for the selected worker queue."""

from importlib import import_module

from worker.brokers import (
    application_broker,
    application_retry_schedule_source,
    infrastructure_broker,
)
from worker.schedulers import make_scheduler
from worker.settings import WorkerRole, WorkerRuntimeSettings

_role = WorkerRuntimeSettings().role
if _role is WorkerRole.PROVISIONING:
    import_module("worker.tasks.infrastructure")

    broker = infrastructure_broker
    scheduler = make_scheduler(broker)
else:
    for _task_module in ("builds", "deployments", "environments", "resources", "source_control"):
        import_module(f"worker.tasks.{_task_module}")

    broker = application_broker
    scheduler = make_scheduler(broker, (application_retry_schedule_source,))
