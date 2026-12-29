"""TaskIQ task registrations and lazy module loading for worker roles."""

from importlib import import_module
from types import ModuleType

from worker.settings import WorkerRole

_APPLICATION_TASK_MODULES = (
    "builds",
    "deployments",
    "environments",
    "resources",
    "source_control",
    "hosting",
)
_INFRASTRUCTURE_TASK_MODULES = ("infrastructure",)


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
    from worker.tasks.compatibility import register_legacy_task_aliases

    register_legacy_task_aliases(role)
    return modules
