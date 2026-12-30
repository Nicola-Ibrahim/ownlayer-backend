"""TaskIQ registrations for resource operation use cases."""

from datetime import timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_TOPIC,
)
from worker.brokers import application_broker as broker
from worker.jobs.resources.execute_operation import ExecuteResourceOperationJob
from worker.jobs.resources.expiration import ExpireResourceLeasesJob
from worker.jobs.resources.reconciliation import ReconcileResourceProvidersJob
from worker.jobs.resources.recovery import RecoverResourceOperationsJob
from worker.settings import TaskiqSettings

RESOURCE_OPERATION_RECOVERY_TASK = "resource.operation.recover.v1"
RESOURCE_PROVIDER_RECONCILIATION_TASK = "resource.provider.reconcile.v1"
EXPIRED_RESOURCE_SWEEP_TASK = "resource.expire.v1"


@broker.task(task_name=RESOURCE_OPERATION_TOPIC, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def process_resource_operation(
    operation_id: UUID,
    worker: FromDishka[ExecuteResourceOperationJob | None],
) -> None:
    if worker is None:
        raise RuntimeError("Resource operation processing is not configured")
    await worker.execute(operation_id)


@broker.task(
    task_name=RESOURCE_OPERATION_RECOVERY_TASK,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_resource_operations(
    handler: FromDishka[RecoverResourceOperationsJob],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))


@broker.task(
    task_name=RESOURCE_PROVIDER_RECONCILIATION_TASK,
    schedule=[{"interval": 300}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def reconcile_provider_state(
    handler: FromDishka[ReconcileResourceProvidersJob | None],
) -> None:
    if handler is not None:
        await handler.execute()


@broker.task(
    task_name=EXPIRED_RESOURCE_SWEEP_TASK,
    schedule=[{"interval": 60}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def sweep_expired_resources(
    handler: FromDishka[ExpireResourceLeasesJob | None],
) -> int:
    if handler is None:
        return 0
    return await handler.execute()
