"""TaskIQ registrations for deployment and environment use cases."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_TOPIC,
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    PREVIEW_DEPLOY_TOPIC,
)
from worker.brokers import application_broker as broker
from worker.jobs.deployments.customer_workflow import (
    CustomerWorkflowApplicationDeploymentJob,
)
from worker.jobs.deployments.deploy import DeployApplicationJob
from worker.jobs.deployments.preview import (
    DeployPreviewJob,
    RecoverPreviewApplicationDeploymentsJob,
)
from worker.jobs.deployments.recovery import RecoverApplicationDeploymentExecutionsJob
from worker.settings import TaskiqSettings

DEPLOYMENT_RECOVERY_TASK = "application.deploy.recover.v1"
PREVIEW_DEPLOYMENT_RECOVERY_TASK = "preview.deploy.recover.v1"


@broker.task(task_name=APPLICATION_DEPLOY_TOPIC, retry_on_error=True, max_retries=5, delay=5)
@inject(patch_module=True)
async def process_deployment(
    deployment_id: UUID,
    generation: int,
    worker: FromDishka[DeployApplicationJob],
) -> None:
    await worker.execute(deployment_id=deployment_id, generation=generation)


@broker.task(
    task_name=APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def process_customer_deployment(
    deployment_id: UUID,
    generation: int,
    worker: FromDishka[CustomerWorkflowApplicationDeploymentJob],
    version: int | None = None,
) -> None:
    await worker.execute(deployment_id=deployment_id, generation=generation, version=version)


@broker.task(
    task_name=DEPLOYMENT_RECOVERY_TASK,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_deployments(
    handler: FromDishka[RecoverApplicationDeploymentExecutionsJob],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(cooldown=timedelta(seconds=settings.recovery_rearm_seconds))


@broker.task(task_name=PREVIEW_DEPLOY_TOPIC, retry_on_error=True, max_retries=5, delay=5)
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
    task_name=PREVIEW_DEPLOYMENT_RECOVERY_TASK,
    schedule=[{"interval": 30}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def recover_preview_deployments(
    handler: FromDishka[RecoverPreviewApplicationDeploymentsJob],
    settings: FromDishka[TaskiqSettings],
) -> int:
    return await handler.execute(
        now=datetime.now(UTC),
        cooldown=timedelta(seconds=settings.recovery_rearm_seconds),
    )
