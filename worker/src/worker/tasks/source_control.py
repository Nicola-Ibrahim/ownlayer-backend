"""TaskIQ registrations for repository source preparation use cases."""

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
    project_id: UUID,
    worker: FromDishka[PrepareSourceJob | None],
) -> None:
    if worker is None:
        raise RuntimeError("Source preparation execution is disabled")
    await worker.execute(
        preparation_id=preparation_id, generation=generation, project_id=project_id
    )


@broker.task(
    task_name=PRIVATE_REPOSITORY_CREATION_TOPIC, retry_on_error=True, max_retries=5, delay=5
)
@inject(patch_module=True)
async def create_private_repository(
    creation_id: UUID,
    worker: FromDishka[CreatePrivateRepositoryJob | None],
) -> None:
    if worker is None:
        raise RuntimeError("Repository creation execution is disabled")
    await worker.execute(creation_id)


@broker.task(task_name=SOURCE_IMPORT_TOPIC, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def publish_source_import(
    import_id: UUID,
    worker: FromDishka[PublishSourceImportJob | None],
) -> None:
    if worker is None:
        raise RuntimeError("Source import execution is disabled")
    await worker.execute(import_id)
