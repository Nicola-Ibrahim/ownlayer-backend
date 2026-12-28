"""Scheduled expiry recovery for temporary environment instances."""

from dishka.integrations.taskiq import FromDishka, inject

from hub.application.messages.environments import (
    CLOSED_PULL_REQUEST_PREVIEW_SWEEP,
    ENVIRONMENT_INSTANCE_EXPIRY,
    PULL_REQUEST_PREVIEW_CLEANUP,
)
from worker.application.deployments.maintenance import (
    CleanupPullRequestPreviewsHandler,
    ExpireEnvironmentInstancesHandler,
    SweepClosedPullRequestPreviewsHandler,
)
from worker.brokers import application_broker as broker


@broker.task(
    task_name=ENVIRONMENT_INSTANCE_EXPIRY,
    schedule=[{"interval": 60}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def expire_environment_instances(
    handler: FromDishka[ExpireEnvironmentInstancesHandler],
) -> int:
    """Turn expired environments into durable resource/deployment cleanup requests."""
    result = await handler.execute()
    return result.requested


@broker.task(
    task_name=CLOSED_PULL_REQUEST_PREVIEW_SWEEP,
    schedule=[{"interval": 60}],
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def cleanup_closed_pull_request_previews(
    handler: FromDishka[SweepClosedPullRequestPreviewsHandler],
) -> int:
    """Request cleanup when GitHub confirms the preview's pull request is closed."""
    result = await handler.execute()
    return result.requested


@broker.task(
    task_name=PULL_REQUEST_PREVIEW_CLEANUP,
    retry_on_error=True,
    max_retries=5,
    delay=5,
)
@inject(patch_module=True)
async def cleanup_pull_request_preview(
    provider_repository_id: str,
    pull_request_number: int,
    handler: FromDishka[CleanupPullRequestPreviewsHandler],
) -> int:
    """Request durable cleanup for previews named by a verified GitHub webhook."""
    result = await handler.execute(
        provider_repository_id=provider_repository_id,
        pull_request_number=pull_request_number,
    )
    return result.requested
