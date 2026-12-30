"""TaskIQ registrations for repository source preparation use cases."""

from datetime import timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from ownlayer_contracts.source_control import (
    PRIVATE_REPOSITORY_CREATION_TOPIC,
    SOURCE_IMPORT_TOPIC,
    SOURCE_PREPARATION_TOPIC,
)
from worker.brokers import application_broker as broker
from worker.jobs.repositories.create_private_repository import CreatePrivateRepositoryJob
from worker.jobs.source_control.prepare_source import PrepareSourceJob
from worker.jobs.source_control.publish_source_import import PublishSourceImportJob
from worker.jobs.source_control.recover_external_operations import (
    RecoverExternalSourceOperationsJob,
)
from worker.jobs.source_control.recover_preparations import RecoverSourcePreparationsJob
from worker.settings import TaskiqSettings

SOURCE_PREPARATION_RECOVERY_TASK = "source.prepare.recover.v1"
SOURCE_OPERATION_RECOVERY_TASK = "source.operation.recover.v1"


@broker.task(
    task_name=SOURCE_PREPARATION_TOPIC,
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def prepare_repository_source(
    preparation_id: UUID,
    generation: int,
    worker: FromDishka[PrepareSourceJob],
) -> None:
    await worker.execute(preparation_id=preparation_id, generation=generation)


@broker.task(
    task_name=SOURCE_PREPARATION_RECOVERY_TASK,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_source_preparations(
    handler: FromDishka[RecoverSourcePreparationsJob],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))


@broker.task(
    task_name=PRIVATE_REPOSITORY_CREATION_TOPIC, retry_on_error=True, max_retries=5, delay=5
)
@inject(patch_module=True)
async def create_private_repository(
    creation_id: UUID,
    worker: FromDishka[CreatePrivateRepositoryJob],
) -> None:
    await worker.execute(creation_id)


@broker.task(task_name=SOURCE_IMPORT_TOPIC, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def publish_source_import(
    import_id: UUID,
    worker: FromDishka[PublishSourceImportJob],
) -> None:
    await worker.execute(import_id)


@broker.task(
    task_name=SOURCE_OPERATION_RECOVERY_TASK,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_external_source_operations(
    handler: FromDishka[RecoverExternalSourceOperationsJob],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))
