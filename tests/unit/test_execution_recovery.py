import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from hub.application.delivery.builds.recovery import RecoverBuildExecutionsHandler
from hub.application.delivery.deployments.recovery import RecoverDeploymentExecutionsHandler
from hub.application.environments.process_preview_deployment import (
    RecoverPreviewDeploymentsHandler,
)
from hub.application.messages.delivery import (
    BUILD_EXECUTION,
    CUSTOMER_BUILD_CANCELLATION,
    CUSTOMER_BUILD_EXECUTION,
    CUSTOMER_DEPLOYMENT_EXECUTION,
    DEPLOYMENT_EXECUTION,
)
from hub.application.messages.environments import PREVIEW_DEPLOYMENT
from hub.application.messages.source_control import SOURCE_PREPARATION_EXECUTION
from hub.application.source_control.source.recovery import RecoverSourcePreparationsHandler
from hub.domain.delivery.build import BuildExecutionStrategy
from hub.domain.delivery.deployment import DeploymentExecutionStrategy


class _Outbox:
    def __init__(self) -> None:
        self.messages = ()

    async def rearm(self, messages, *, now, cooldown):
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
        RecoverBuildExecutionsHandler(Queue(), outbox).execute(cooldown=timedelta(seconds=30))
    )

    assert result == 3
    assert tuple(message.topic for message in outbox.messages) == (
        BUILD_EXECUTION,
        CUSTOMER_BUILD_EXECUTION,
        CUSTOMER_BUILD_CANCELLATION,
    )
    assert outbox.messages[0].strategy is BuildExecutionStrategy.HUB_MANAGED
    assert outbox.messages[1].strategy is BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
    assert outbox.messages[2].build_id == cancel_id


def test_deployment_recovery_uses_execution_strategy_topics() -> None:
    internal_id, external_id = uuid4(), uuid4()

    class Queue:
        async def recoverable_deployments(self):
            return ((internal_id, 3),)

        async def recoverable_external_deployments(self):
            return ((external_id, 5),)

    outbox = _Outbox()
    result = asyncio.run(
        RecoverDeploymentExecutionsHandler(Queue(), outbox).execute(cooldown=timedelta(seconds=30))
    )

    assert result == 2
    assert tuple(message.topic for message in outbox.messages) == (
        DEPLOYMENT_EXECUTION,
        CUSTOMER_DEPLOYMENT_EXECUTION,
    )
    assert outbox.messages[0].strategy is DeploymentExecutionStrategy.HUB_MANAGED
    assert outbox.messages[1].strategy is DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS


def test_source_preparation_recovery_preserves_generation() -> None:
    preparation_id = uuid4()

    class Queue:
        async def recoverable(self):
            return ((preparation_id, 6),)

    outbox = _Outbox()
    result = asyncio.run(
        RecoverSourcePreparationsHandler(Queue(), outbox).execute(cooldown=timedelta(seconds=30))
    )

    assert result == 1
    assert outbox.messages[0].topic == SOURCE_PREPARATION_EXECUTION
    assert outbox.messages[0].preparation_id == preparation_id
    assert outbox.messages[0].generation == 6


def test_preview_recovery_only_rearms_ready_unexpired_instances() -> None:
    now = datetime.now(UTC)
    ready_id, incomplete_id, expired_id = uuid4(), uuid4(), uuid4()
    instances = (
        SimpleNamespace(
            id=ready_id,
            project_id=uuid4(),
            build_id=uuid4(),
            preview_deployment_is_ready=True,
            expires_at=now + timedelta(minutes=5),
        ),
        SimpleNamespace(
            id=incomplete_id,
            project_id=uuid4(),
            build_id=uuid4(),
            preview_deployment_is_ready=False,
            expires_at=now + timedelta(minutes=5),
        ),
        SimpleNamespace(
            id=expired_id,
            project_id=uuid4(),
            build_id=uuid4(),
            preview_deployment_is_ready=True,
            expires_at=now,
        ),
    )

    class Environments:
        called = False

        async def preview_instances(self, *, after, limit):
            assert limit == 10
            if self.called:
                return ()
            self.called = True
            return instances

    outbox = _Outbox()
    result = asyncio.run(
        RecoverPreviewDeploymentsHandler(Environments(), outbox).execute(
            now=now,
            cooldown=timedelta(seconds=30),
            limit=10,
        )
    )

    assert result == 1
    assert len(outbox.messages) == 1
    assert outbox.messages[0].topic == PREVIEW_DEPLOYMENT
    assert outbox.messages[0].environment_id == ready_id
