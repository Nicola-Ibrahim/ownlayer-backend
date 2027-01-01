"""Backend selects deployment runtime inputs from current business state."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest

from hub.application.delivery.deployments.get_runtime_context import (
    GetDeploymentRuntimeContextCommand,
    GetDeploymentRuntimeContextHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import ApplicationEndpoint
from hub.domain.environments.instance import EnvironmentDependency, EnvironmentInstance
from hub.domain.projects.environment import Environment, EnvironmentName
from ownlayer_contracts.delivery import (
    DeploymentRuntimeContextRequest,
)


class DeploymentRepository:
    def __init__(self, deployment) -> None:
        self.deployment = deployment

    async def get_for_execution_context(self, *, deployment_id):
        if self.deployment.id == deployment_id:
            return self.deployment
        return None


class EnvironmentRepository:
    def __init__(self, environment) -> None:
        self.environment = environment

    async def get(self, *, project_id, instance_id):
        if (self.environment.project_id, self.environment.id) == (project_id, instance_id):
            return self.environment
        return None


def _deployment_and_environment():
    from tests.unit.deployment_fixtures import requested_deployment

    deployment = requested_deployment()
    deployment = deployment.apply_execution_observation(
        generation=deployment.generation,
        expected_version=deployment.version,
        operation="deploying",
        outcome="succeeded",
        attempt=1,
        started_at=deployment.created_at + timedelta(seconds=1),
        completed_at=deployment.created_at + timedelta(seconds=2),
        endpoint=ApplicationEndpoint("https://preview.example.test", "route-123"),
    )
    environment = EnvironmentInstance.request(
        instance_id=deployment.environment_id,
        project_id=deployment.project_id,
        definition=Environment(uuid4(), deployment.project_id, EnvironmentName("preview")),
        owner_id=uuid4(),
        source_repository_id=deployment.repository_id,
        source_revision=deployment.artifact.source_revision,
        resources=(),
        deployments=(
            EnvironmentDependency(deployment.id, deployment.project_id, deployment.environment_id),
        ),
        now=deployment.created_at,
        expires_at=deployment.created_at + timedelta(hours=4),
    ).start_preparation(generation=1, now=deployment.created_at + timedelta(seconds=1))
    return deployment, environment


def test_backend_runtime_context_uses_current_deployment_and_environment_state():
    deployment, environment = _deployment_and_environment()
    handler = GetDeploymentRuntimeContextHandler(
        DeploymentRepository(deployment), EnvironmentRepository(environment)
    )

    context = asyncio.run(
        handler.execute(
            GetDeploymentRuntimeContextCommand(
                request=DeploymentRuntimeContextRequest(
                    deployment_id=deployment.id,
                    generation=deployment.generation,
                )
            )
        )
    )

    assert context.deployment_id == deployment.id
    assert context.project_id == deployment.project_id
    assert context.environment_id == environment.id
    assert context.target_id == deployment.target_id
    assert context.image_digest == deployment.artifact.digest
    assert context.source_commit_sha == deployment.artifact.source_revision.commit_sha
    assert context.configuration_digest == deployment.artifact.configuration_digest
    assert context.port == deployment.specification.port
    assert context.cpu_millis == deployment.specification.resources.cpu_millis
    assert context.variables == ()


def test_backend_runtime_context_rejects_stale_generation():
    deployment, environment = _deployment_and_environment()
    handler = GetDeploymentRuntimeContextHandler(
        DeploymentRepository(deployment), EnvironmentRepository(environment)
    )

    with pytest.raises(HubApplicationError):
        asyncio.run(
            handler.execute(
                GetDeploymentRuntimeContextCommand(
                    request=DeploymentRuntimeContextRequest(
                        deployment_id=deployment.id,
                        generation=deployment.generation + 1,
                    )
                )
            )
        )
