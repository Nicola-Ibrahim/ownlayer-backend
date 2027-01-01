"""TaskIQ task registrations and lazy module loading for worker roles."""

from importlib import import_module
from types import ModuleType

from worker.settings import WorkerRole

_APPLICATION_TASK_MODULES = (
    "builds",
    "deployments",
    "environments",
    "source_control",
    "hosting",
    "resource_expiration",
)
_INFRASTRUCTURE_TASK_MODULES = ("infrastructure", "resources")


def load_task_modules(role: WorkerRole | None = None) -> tuple[ModuleType, ...]:
    """Import registrations for one role, or all roles in the relay process."""
    names: tuple[str, ...]
    if role is WorkerRole.PROVISIONING:
        names = _INFRASTRUCTURE_TASK_MODULES
    elif role is WorkerRole.APPLICATION:
        names = _APPLICATION_TASK_MODULES
    else:
        names = (*_APPLICATION_TASK_MODULES, *_INFRASTRUCTURE_TASK_MODULES)
    modules = tuple(import_module(f"worker.tasks.{name}") for name in names)
    return modules
