"""TaskIQ worker entry point for application or provisioning execution tasks."""

from importlib import import_module

from worker.brokers import application_broker, infrastructure_broker
from worker.composition import make_worker_container, validate_worker_startup
from worker.runtime_hooks import bind_worker_runtime
from worker.settings import WorkerRole, WorkerRuntimeSettings

_role = WorkerRuntimeSettings().role
if _role is WorkerRole.PROVISIONING:
    import_module("worker.tasks.infrastructure")

    broker = infrastructure_broker
    container = make_worker_container(role=_role)
    bind_worker_runtime(broker, container, on_startup=validate_worker_startup)
else:
    for _task_module in ("builds", "deployments", "environments", "resources", "source_control"):
        import_module(f"worker.tasks.{_task_module}")

    broker = application_broker
    container = make_worker_container(role=_role)
    bind_worker_runtime(broker, container)
