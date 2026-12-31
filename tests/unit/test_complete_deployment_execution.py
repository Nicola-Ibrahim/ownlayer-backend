"""Backend applies fenced Worker deployment results to business state."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from hub.application.delivery.deployments.complete_execution import (
    CompleteDeploymentExecutionCommand,
    CompleteDeploymentExecutionHandler,
)
from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentStatus,
    ApplicationEndpoint,
)
from hub.domain.environments.instance import EnvironmentInstanceStatus
from ownlayer_contracts.delivery import (
    DeploymentEndpointContext,
    DeploymentExecutionResultMessage,
)
from tests.unit.deployment_fixtures import (
    NOW,
    preparing_environment,
    requested_deployment,
)


class DeploymentRepository:
    def __init__(self, deployment):
        self.deployment = deployment
        self.saved = None

    async def get(self, *, project_id, deployment_id):
        if (project_id, deployment_id) != (self.deployment.project_id, self.deployment.id):
            return None
        return self.deployment

    async def save_execution_result(self, deployment, *, log_content):
        self.saved = (deployment, log_content)
        self.deployment = deployment
        return True


class EnvironmentRepository:
    def __init__(self, environment):
        self.environment = environment
        self.saved = None

    async def get(self, *, project_id, instance_id):
        if (project_id, instance_id) != (self.environment.project_id, self.environment.id):
            return None
        return self.environment

    async def save(self, environment):
        self.saved = environment
        self.environment = environment
        return True


class Outbox:
    def __init__(self):
        self.messages = []

    async def schedule(self, message, *, available_at=None):
        self.messages.append((message, available_at))


def result(deployment, *, operation, outcome="succeeded", **changes):
    return DeploymentExecutionResultMessage(
        deployment_id=deployment.id,
        project_id=deployment.project_id,
        environment_id=deployment.environment_id,
        generation=deployment.generation,
        expected_version=deployment.version,
        attempt=1,
        operation=operation,
        outcome=outcome,
        started_at=NOW + timedelta(seconds=10),
        completed_at=NOW + timedelta(seconds=11),
        **changes,
    )


def test_deploy_result_is_applied_and_next_health_observation_is_scheduled():
    deployment = requested_deployment()
    deployments = DeploymentRepository(deployment)
    environments = EnvironmentRepository(preparing_environment(deployment))
    outbox = Outbox()
    handler = CompleteDeploymentExecutionHandler(deployments, environments, outbox)
    endpoint = DeploymentEndpointContext(url="https://preview.example.test", routing_reference="r1")

    asyncio.run(
        handler.execute(
            CompleteDeploymentExecutionCommand(
                message=result(deployment, operation="deploying", endpoint=endpoint)
            )
        )
    )

    assert deployments.saved is not None
    updated = deployments.saved[0]
    assert updated.status is ApplicationDeploymentStatus.VERIFYING
    assert updated.endpoint.url == endpoint.url
    assert len(outbox.messages) == 1
    assert outbox.messages[0][0].payload == {
        "deployment_id": str(deployment.id),
        "generation": deployment.generation,
    }


def test_successful_health_result_updates_environment_readiness():
    deployment = requested_deployment()
    endpoint = ApplicationEndpoint("https://preview.example.test", "r1")
    deployment = deployment.apply_execution_observation(
        generation=deployment.generation,
        expected_version=deployment.version,
        operation="deploying",
        outcome="succeeded",
        attempt=1,
        started_at=NOW + timedelta(seconds=10),
        completed_at=NOW + timedelta(seconds=11),
        endpoint=endpoint,
    )
    environments = EnvironmentRepository(preparing_environment(deployment))
    deployments = DeploymentRepository(deployment)
    handler = CompleteDeploymentExecutionHandler(deployments, environments, Outbox())
    message = DeploymentExecutionResultMessage(
        deployment_id=deployment.id,
        project_id=deployment.project_id,
        environment_id=deployment.environment_id,
        generation=deployment.generation,
        expected_version=deployment.version,
        attempt=2,
        operation="verifying",
        outcome="succeeded",
        healthy=True,
        started_at=NOW + timedelta(seconds=10),
        completed_at=NOW + timedelta(seconds=12),
    )

    asyncio.run(handler.execute(CompleteDeploymentExecutionCommand(message=message)))

    assert deployments.saved[0].status is ApplicationDeploymentStatus.READY
    assert environments.saved is not None
    assert environments.saved.status is EnvironmentInstanceStatus.READY


def test_stale_deployment_result_does_not_change_business_state():
    deployment = requested_deployment()
    deployments = DeploymentRepository(deployment)
    environments = EnvironmentRepository(preparing_environment(deployment))
    outbox = Outbox()
    handler = CompleteDeploymentExecutionHandler(deployments, environments, outbox)
    stale = result(
        deployment,
        operation="deploying",
        endpoint=DeploymentEndpointContext(
            url="https://preview.example.test", routing_reference="r1"
        ),
    ).model_copy(update={"expected_version": deployment.version + 1})

    asyncio.run(handler.execute(CompleteDeploymentExecutionCommand(message=stale)))

    assert deployments.saved is None
    assert environments.saved is None
    assert not outbox.messages


@pytest.mark.parametrize(
    "observation",
    [
        {"healthy": True},
        {"provider_absent": True},
    ],
)
def test_deployment_result_rejects_observations_incompatible_with_operation(observation):
    with pytest.raises(ValidationError):
        DeploymentExecutionResultMessage(
            deployment_id=uuid4(),
            project_id=uuid4(),
            environment_id=uuid4(),
            generation=1,
            expected_version=0,
            attempt=1,
            operation="deploying",
            outcome="succeeded",
            endpoint=DeploymentEndpointContext(
                url="https://preview.example.test", routing_reference="r1"
            ),
            started_at=NOW,
            completed_at=NOW + timedelta(seconds=1),
            **observation,
        )
