"""TaskIQ registrations for build and customer workflow use cases."""

from datetime import timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from ownlayer_contracts.delivery import (
    IMAGE_BUILD_CANCEL_TOPIC,
    IMAGE_BUILD_TOPIC,
    IMAGE_BUILD_WORKFLOW_TOPIC,
)
from ownlayer_contracts.tasks import BUILD_RECOVERY_TASK
from worker.brokers import application_broker as broker
from worker.jobs.builds.build_image import BuildImageJob
from worker.jobs.builds.customer_workflow import CustomerWorkflowImageBuildJob
from worker.jobs.builds.recovery import RecoverImageBuildExecutionsJob
from worker.settings import TaskiqSettings


@broker.task(task_name=IMAGE_BUILD_TOPIC, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def process_build(
    build_id: UUID,
    generation: int,
    worker: FromDishka[BuildImageJob],
    attempt: int = 1,
) -> None:
    await worker.execute(build_id=build_id, generation=generation, attempt=attempt)


@broker.task(task_name=IMAGE_BUILD_WORKFLOW_TOPIC, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def process_customer_build(
    build_id: UUID,
    generation: int,
    worker: FromDishka[CustomerWorkflowImageBuildJob],
    version: int | None = None,
    attempt: int = 1,
) -> None:
    await worker.execute(
        build_id=build_id,
        generation=generation,
        version=version,
        attempt=attempt,
    )


@broker.task(task_name=IMAGE_BUILD_CANCEL_TOPIC, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def cancel_customer_build(
    build_id: UUID, generation: int, worker: FromDishka[CustomerWorkflowImageBuildJob]
) -> None:
    await worker.cancel(build_id=build_id, generation=generation)


@broker.task(
    task_name=BUILD_RECOVERY_TASK,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_builds(
    handler: FromDishka[RecoverImageBuildExecutionsJob],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))
