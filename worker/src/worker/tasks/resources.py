"""TaskIQ registrations for resource operation use cases."""

from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_TOPIC,
)
from worker.brokers import application_broker
from worker.brokers import infrastructure_broker as broker
from worker.jobs.resources.execute_operation import ExecuteResourceOperationJob
from worker.jobs.resources.expiration import ExpireResourceLeasesJob
from worker.jobs.resources.reconciliation import RequestResourceReconciliationJob
from worker.jobs.resources.recovery import RecoverResourceOperationsJob

RESOURCE_OPERATION_RECOVERY_TASK = "resource.operation.recover.v1"
RESOURCE_LEASE_EXPIRY_TASK = "resource.lease.expire.v1"
RESOURCE_PROVIDER_RECONCILIATION_TASK = "resource.provider.reconcile.v1"


@application_broker.task(
    task_name=RESOURCE_LEASE_EXPIRY_TASK,
    schedule=[{"interval": 60}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def expire_resource_leases(
    job: FromDishka[ExpireResourceLeasesJob | None],
) -> None:
    if job is not None:
        await job.execute()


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
) -> int:
    return await handler.execute()


@broker.task(
    task_name=RESOURCE_PROVIDER_RECONCILIATION_TASK,
    schedule=[{"interval": 300}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def request_resource_provider_reconciliation(
    job: FromDishka[RequestResourceReconciliationJob | None],
) -> None:
    if job is not None:
        await job.execute()
