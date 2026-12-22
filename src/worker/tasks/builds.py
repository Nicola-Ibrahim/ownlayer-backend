"""TaskIQ registrations for build and customer workflow use cases."""

from datetime import timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from hub.application.delivery.builds.process import BuildWorkerHandler
from hub.application.delivery.builds.process_customer import CustomerWorkflowBuildWorker
from hub.application.delivery.builds.recovery import RecoverBuildExecutionsHandler
from hub.application.messages.delivery import (
    BUILD_EXECUTION,
    BUILD_RECOVERY,
    CUSTOMER_BUILD_CANCELLATION,
    CUSTOMER_BUILD_EXECUTION,
)
from worker.brokers import application_broker as broker
from worker.settings import TaskiqSettings


@broker.task(task_name=BUILD_EXECUTION, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def process_build(
    build_id: UUID, generation: int, worker: FromDishka[BuildWorkerHandler]
) -> None:
    await worker.process(build_id=build_id, generation=generation)


@broker.task(task_name=CUSTOMER_BUILD_EXECUTION, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def process_customer_build(
    build_id: UUID,
    generation: int,
    worker: FromDishka[CustomerWorkflowBuildWorker],
    version: int | None = None,
) -> None:
    await worker.process(build_id=build_id, generation=generation, version=version)


@broker.task(task_name=CUSTOMER_BUILD_CANCELLATION, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def cancel_customer_build(
    build_id: UUID, generation: int, worker: FromDishka[CustomerWorkflowBuildWorker]
) -> None:
    await worker.cancel(build_id=build_id, generation=generation)


@broker.task(
    task_name=BUILD_RECOVERY,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_builds(
    handler: FromDishka[RecoverBuildExecutionsHandler],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))
