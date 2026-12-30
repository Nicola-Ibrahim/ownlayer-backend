import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_TOPIC,
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    IMAGE_BUILD_CANCEL_TOPIC,
    IMAGE_BUILD_TOPIC,
    IMAGE_BUILD_WORKFLOW_TOPIC,
    PREVIEW_DEPLOY_TOPIC,
    preview_deploy,
)
from ownlayer_contracts.source_control import (
    SOURCE_PREPARATION_TOPIC,
)
from worker.jobs.builds.recovery import RecoverImageBuildExecutionsJob
from worker.jobs.deployments.preview import (
    RecoverPreviewApplicationDeploymentsJob,
)
from worker.jobs.deployments.recovery import RecoverApplicationDeploymentExecutionsJob
from worker.jobs.source_control.recover_preparations import RecoverSourcePreparationsJob


class _Outbox:
    def __init__(self) -> None:
        self.messages = ()

    async def rearm(self, messages, *, cooldown):
        self.messages = messages
        return len(messages)


def test_build_recovery_rearms_internal_external_and_cancellation_messages() -> None:
    internal_id, external_id, cancel_id = uuid4(), uuid4(), uuid4()

    class Queue:
        async def recoverable_builds(self):
            return ((internal_id, 2),)

        async def recoverable_external_builds(self):
            return ((external_id, 4),)

        async def recoverable_external_cancellations(self):
            return ((cancel_id, 7),)

    outbox = _Outbox()
    result = asyncio.run(
        RecoverImageBuildExecutionsJob(Queue(), outbox).execute(cooldown=timedelta(seconds=30))
    )

    assert result == 3
    assert tuple(message.topic for message in outbox.messages) == (
        IMAGE_BUILD_TOPIC,
        IMAGE_BUILD_WORKFLOW_TOPIC,
        IMAGE_BUILD_CANCEL_TOPIC,
    )
    assert outbox.messages[0].payload["build_id"] == str(internal_id)
    assert outbox.messages[1].payload["build_id"] == str(external_id)
    assert outbox.messages[2].payload["build_id"] == str(cancel_id)


def test_deployment_recovery_uses_execution_strategy_topics() -> None:
    internal_id, external_id = uuid4(), uuid4()

    class Queue:
        async def recoverable_deployments(self):
            return ((internal_id, 3),)

        async def recoverable_external_deployments(self):
            return ((external_id, 5),)

    outbox = _Outbox()
    result = asyncio.run(
        RecoverApplicationDeploymentExecutionsJob(Queue(), outbox).execute(
            cooldown=timedelta(seconds=30)
        )
    )

    assert result == 2
    assert tuple(message.topic for message in outbox.messages) == (
        APPLICATION_DEPLOY_TOPIC,
        APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    )


def test_source_preparation_recovery_preserves_generation() -> None:
    preparation_id = uuid4()

    class Queue:
        async def recoverable(self):
            return ((preparation_id, 6),)

    outbox = _Outbox()
    result = asyncio.run(
        RecoverSourcePreparationsJob(Queue(), outbox).execute(cooldown=timedelta(seconds=30))
    )

    assert result == 1
    assert outbox.messages[0].topic == SOURCE_PREPARATION_TOPIC
    assert outbox.messages[0].payload["preparation_id"] == str(preparation_id)
    assert outbox.messages[0].payload["generation"] == 6


def test_preview_recovery_only_rearms_ready_unexpired_instances() -> None:
    now = datetime.now(UTC)
    ready_id = uuid4()
    project_id, build_id = uuid4(), uuid4()
    expected = preview_deploy(project_id, ready_id, build_id)

    class PreviewExecution:
        async def recoverable(self, *, now, limit):
            assert limit == 10
            assert now == now_value
            return (expected,)

    now_value = now

    outbox = _Outbox()
    result = asyncio.run(
        RecoverPreviewApplicationDeploymentsJob(PreviewExecution(), outbox).execute(
            now=now,
            cooldown=timedelta(seconds=30),
            limit=10,
        )
    )

    assert result == 1
    assert len(outbox.messages) == 1
    assert outbox.messages[0].topic == PREVIEW_DEPLOY_TOPIC
    assert outbox.messages[0].payload["environment_id"] == str(ready_id)
