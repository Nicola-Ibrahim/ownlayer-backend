"""TaskIQ registrations for durable customer hosting mutations."""

from datetime import timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from ownlayer_contracts.hosting import (
    HOSTING_CONFIGURATION_PUBLISH_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_TOPIC,
    HOSTING_DELIVERY_DISCONNECT_TOPIC,
)
from worker.brokers import application_broker as broker
from worker.jobs.hosting.configure_delivery import ConfigureHostingDeliveryJob
from worker.jobs.hosting.disconnect_delivery import DisconnectHostingDeliveryJob
from worker.jobs.hosting.publish_configuration import PublishHostingConfigurationJob
from worker.jobs.hosting.recovery import RecoverHostingMutationsJob
from worker.settings import TaskiqSettings

HOSTING_MUTATION_RECOVERY_TASK = "hosting.mutation.recover.v1"


@broker.task(
    task_name=HOSTING_CONFIGURATION_PUBLISH_TOPIC, retry_on_error=True, max_retries=5, delay=5
)
@inject(patch_module=True)
async def publish_hosting_configuration(
    project_id: UUID,
    revision: int,
    worker: FromDishka[PublishHostingConfigurationJob],
) -> None:
    await worker.execute(project_id, revision)


@broker.task(
    task_name=HOSTING_DELIVERY_CONFIGURE_TOPIC, retry_on_error=True, max_retries=5, delay=5
)
@inject(patch_module=True)
async def configure_hosting_delivery(
    project_id: UUID,
    revision: int,
    worker: FromDishka[ConfigureHostingDeliveryJob],
) -> None:
    await worker.execute(project_id, revision)


@broker.task(
    task_name=HOSTING_DELIVERY_DISCONNECT_TOPIC, retry_on_error=True, max_retries=5, delay=5
)
@inject(patch_module=True)
async def disconnect_hosting_delivery(
    project_id: UUID,
    revision: int,
    worker: FromDishka[DisconnectHostingDeliveryJob],
) -> None:
    await worker.execute(project_id, revision)


@broker.task(
    task_name=HOSTING_MUTATION_RECOVERY_TASK,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_hosting_mutations(
    handler: FromDishka[RecoverHostingMutationsJob],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))
