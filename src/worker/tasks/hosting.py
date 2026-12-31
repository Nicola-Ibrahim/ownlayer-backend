"""TaskIQ registrations for durable customer hosting mutations."""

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


@broker.task(
    task_name=HOSTING_CONFIGURATION_PUBLISH_TOPIC, retry_on_error=True, max_retries=5, delay=5
)
@inject(patch_module=True)
async def publish_hosting_configuration(
    project_id: UUID,
    revision: int,
    worker: FromDishka[PublishHostingConfigurationJob | None],
) -> None:
    if worker is None:
        raise RuntimeError("Hosting configuration publication is disabled")
    await worker.execute(project_id, revision)


@broker.task(
    task_name=HOSTING_DELIVERY_CONFIGURE_TOPIC, retry_on_error=True, max_retries=5, delay=5
)
@inject(patch_module=True)
async def configure_hosting_delivery(
    project_id: UUID,
    revision: int,
    worker: FromDishka[ConfigureHostingDeliveryJob | None],
) -> None:
    if worker is None:
        raise RuntimeError("Hosting delivery configuration is disabled")
    await worker.execute(project_id, revision)


@broker.task(
    task_name=HOSTING_DELIVERY_DISCONNECT_TOPIC, retry_on_error=True, max_retries=5, delay=5
)
@inject(patch_module=True)
async def disconnect_hosting_delivery(
    project_id: UUID,
    revision: int,
    worker: FromDishka[DisconnectHostingDeliveryJob | None],
) -> None:
    if worker is None:
        raise RuntimeError("Hosting delivery disconnection is disabled")
    await worker.execute(project_id, revision)
