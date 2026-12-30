"""Scheduled expiry recovery for temporary environment instances."""

from dishka.integrations.taskiq import FromDishka, inject

from ownlayer_contracts.delivery import (
    PREVIEW_CLEANUP_TOPIC,
)
from worker.brokers import application_broker as broker
from worker.jobs.deployments.maintenance import (
    CleanupPullRequestPreviewsJob,
    ExpireEnvironmentInstancesJob,
    SweepClosedPullRequestPreviewsJob,
)

ENVIRONMENT_INSTANCE_EXPIRY_TASK = "environment.expire.v1"
CLOSED_PULL_REQUEST_PREVIEW_SWEEP_TASK = "preview.sweep.v1"


@broker.task(
    task_name=ENVIRONMENT_INSTANCE_EXPIRY_TASK,
    schedule=[{"interval": 60}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def expire_environment_instances(
    handler: FromDishka[ExpireEnvironmentInstancesJob],
) -> int:
    """Turn expired environments into durable resource/deployment cleanup requests."""
    result = await handler.execute()
    return result.requested


@broker.task(
    task_name=CLOSED_PULL_REQUEST_PREVIEW_SWEEP_TASK,
    schedule=[{"interval": 60}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def cleanup_closed_pull_request_previews(
    handler: FromDishka[SweepClosedPullRequestPreviewsJob],
) -> int:
    """Request cleanup when GitHub confirms the preview's pull request is closed."""
    result = await handler.execute()
    return result.requested


@broker.task(
    task_name=PREVIEW_CLEANUP_TOPIC,
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def cleanup_pull_request_preview(
    provider_repository_id: str,
    pull_request_number: int,
    handler: FromDishka[CleanupPullRequestPreviewsJob],
) -> int:
    """Request durable cleanup for previews named by a verified GitHub webhook."""
    result = await handler.execute(
        provider_repository_id=provider_repository_id,
        pull_request_number=pull_request_number,
    )
    return result.requested
