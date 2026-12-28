"""TaskIQ registrations for deployment and environment use cases."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from hub.application.messages.delivery import (
    CUSTOMER_DEPLOYMENT_EXECUTION,
    DEPLOYMENT_EXECUTION,
    DEPLOYMENT_RECOVERY,
    PREVIEW_DEPLOYMENT_RECOVERY,
)
from hub.application.messages.environments import PREVIEW_DEPLOYMENT
from worker.brokers import application_broker as broker
from worker.jobs.deployments.customer_workflow import (
    CustomerWorkflowDeploymentJob,
)
from worker.jobs.deployments.deploy import DeployApplicationJob
from worker.jobs.deployments.preview import (
    DeployPreviewJob,
    RecoverPreviewDeploymentsJob,
)
from worker.jobs.deployments.recovery import RecoverDeploymentExecutionsJob
from worker.settings import TaskiqSettings


@broker.task(task_name=DEPLOYMENT_EXECUTION, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def process_deployment(
    deployment_id: UUID,
    generation: int,
    worker: FromDishka[DeployApplicationJob],
) -> None:
    await worker.execute(deployment_id=deployment_id, generation=generation)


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
    worker: FromDishka[CustomerWorkflowDeploymentJob],
    version: int | None = None,
) -> None:
    await worker.execute(deployment_id=deployment_id, generation=generation, version=version)


@broker.task(
    task_name=DEPLOYMENT_RECOVERY,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_deployments(
    handler: FromDishka[RecoverDeploymentExecutionsJob],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))


@broker.task(task_name=PREVIEW_DEPLOYMENT, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def deploy_preview(
    project_id: UUID,
    environment_id: UUID,
    build_id: UUID,
    handler: FromDishka[DeployPreviewJob],
) -> None:
    await handler.execute(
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
    handler: FromDishka[RecoverPreviewDeploymentsJob],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(
        now=datetime.now(UTC),
        cooldown=timedelta(seconds=settings.recovery_rearm_seconds),
    )
