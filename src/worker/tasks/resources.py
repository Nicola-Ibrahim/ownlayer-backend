"""TaskIQ registrations for resource operation use cases."""

from datetime import timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from hub.application.messages.resources import (
    EXPIRED_RESOURCE_SWEEP,
    RESOURCE_OPERATION,
    RESOURCE_OPERATION_RECOVERY,
    RESOURCE_PROVIDER_RECONCILIATION,
)
from worker.application.provisioning.expiration import ExpireResourceLeasesHandler
from worker.application.provisioning.process import ResourceWorkerHandler
from worker.application.provisioning.reconciliation import ReconcileResourceProvidersHandler
from worker.application.provisioning.recovery import RecoverResourceOperationsHandler
from worker.brokers import application_broker as broker
from worker.settings import TaskiqSettings


@broker.task(task_name=RESOURCE_OPERATION, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def process_resource_operation(
    operation_id: UUID,
    worker: FromDishka[ResourceWorkerHandler | None],
) -> None:
    if worker is None:
        raise RuntimeError("Resource operation processing is not configured")
    await worker.process(operation_id)


@broker.task(
    task_name=RESOURCE_OPERATION_RECOVERY,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_resource_operations(
    handler: FromDishka[RecoverResourceOperationsHandler],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))


@broker.task(
    task_name=RESOURCE_PROVIDER_RECONCILIATION,
    schedule=[{"interval": 300}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def reconcile_provider_state(
    handler: FromDishka[ReconcileResourceProvidersHandler | None],
) -> None:
    if handler is not None:
        await handler.execute()


@broker.task(
    task_name=EXPIRED_RESOURCE_SWEEP,
    schedule=[{"interval": 60}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def sweep_expired_resources(
    handler: FromDishka[ExpireResourceLeasesHandler | None],
) -> int:
    if handler is None:
        return 0
    return await handler.execute()
