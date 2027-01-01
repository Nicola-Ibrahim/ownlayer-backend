"""TaskIQ registration for application resource lease expiration."""

from dishka.integrations.taskiq import FromDishka, inject

from ownlayer_contracts.tasks import RESOURCE_LEASE_EXPIRY_TASK
from worker.brokers import application_broker as broker
from worker.jobs.resources.expiration import ExpireResourceLeasesJob


@broker.task(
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
