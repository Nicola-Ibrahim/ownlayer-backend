"""TaskIQ registrations for repository source preparation use cases."""

from datetime import timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from hub.application.messages.source_control import (
    SOURCE_PREPARATION_EXECUTION,
    SOURCE_PREPARATION_RECOVERY,
)
from hub.application.source_control.source.process import ProcessSourcePreparationHandler
from hub.application.source_control.source.recovery import RecoverSourcePreparationsHandler
from worker.brokers import application_broker as broker
from worker.settings import TaskiqSettings


@broker.task(
    task_name=SOURCE_PREPARATION_EXECUTION,
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def prepare_repository_source(
    preparation_id: UUID,
    generation: int,
    worker: FromDishka[ProcessSourcePreparationHandler],
) -> None:
    await worker.process(preparation_id=preparation_id, generation=generation)


@broker.task(
    task_name=SOURCE_PREPARATION_RECOVERY,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_source_preparations(
    handler: FromDishka[RecoverSourcePreparationsHandler],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))
