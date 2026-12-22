"""TaskIQ registrations for deployment and environment use cases."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from hub.application.delivery.deployments.process import DeploymentWorkerHandler
from hub.application.delivery.deployments.process_customer import (
    CustomerWorkflowDeploymentWorker,
)
from hub.application.delivery.deployments.recovery import RecoverDeploymentExecutionsHandler
from hub.application.environments.process_preview_deployment import (
    ProcessPreviewDeploymentHandler,
    RecoverPreviewDeploymentsHandler,
)
from hub.application.messages.delivery import (
    CUSTOMER_DEPLOYMENT_EXECUTION,
    DEPLOYMENT_EXECUTION,
    DEPLOYMENT_RECOVERY,
    PREVIEW_DEPLOYMENT_RECOVERY,
)
from hub.application.messages.environments import PREVIEW_DEPLOYMENT
from worker.brokers import application_broker as broker
from worker.settings import TaskiqSettings


@broker.task(task_name=DEPLOYMENT_EXECUTION, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def process_deployment(
    deployment_id: UUID,
    generation: int,
    worker: FromDishka[DeploymentWorkerHandler],
) -> None:
    await worker.process(deployment_id=deployment_id, generation=generation)


@broker.task(
    task_name=CUSTOMER_DEPLOYMENT_EXECUTION,
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def process_customer_deployment(
    deployment_id: UUID,
    generation: int,
    worker: FromDishka[CustomerWorkflowDeploymentWorker],
    version: int | None = None,
) -> None:
    await worker.process(deployment_id=deployment_id, generation=generation, version=version)


@broker.task(
    task_name=DEPLOYMENT_RECOVERY,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_deployments(
    handler: FromDishka[RecoverDeploymentExecutionsHandler],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))


@broker.task(task_name=PREVIEW_DEPLOYMENT, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def deploy_preview(
    project_id: UUID,
    environment_id: UUID,
    build_id: UUID,
    handler: FromDishka[ProcessPreviewDeploymentHandler],
) -> None:
    await handler.process(
        project_id=project_id,
        environment_id=environment_id,
        build_id=build_id,
    )


@broker.task(
    task_name=PREVIEW_DEPLOYMENT_RECOVERY,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_preview_deployments(
    handler: FromDishka[RecoverPreviewDeploymentsHandler],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(
        now=datetime.now(UTC),
        cooldown=timedelta(seconds=settings.recovery_rearm_seconds),
    )
