import asyncio
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from hub.application.delivery.deployments.delete_application_deployment import (
    DeleteApplicationDeploymentCommand,
    DeleteApplicationDeploymentHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from hub.domain.environments.instance import EnvironmentDependency, EnvironmentInstance
from hub.domain.projects.environment import Environment, EnvironmentName

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


@dataclass(frozen=True)
class DeploymentStub:
    id: UUID
    status: ApplicationDeploymentStatus
    project_id: UUID
    environment_id: UUID
    project_environment_id: UUID | None = None
    generation: int = 1
    version: int = 0
    execution_strategy: ApplicationDeploymentExecutionStrategy = (
        ApplicationDeploymentExecutionStrategy.HUB_MANAGED
    )

    def request_deletion(self, *, now: datetime) -> "DeploymentStub":
        assert now == NOW
        return replace(
            self,
            status=ApplicationDeploymentStatus.DELETING,
            generation=self.generation + 1,
            version=self.version + 1,
        )


class DeploymentRepositoryStub:
    def __init__(self, deployment):
        self.deployment = deployment
        self.saved = []

    async def get(self, *, project_id, deployment_id):
        if self.deployment is None or self.deployment.id != deployment_id:
            return None
        return self.deployment

    async def current_time(self):
        return NOW

    async def save(self, deployment):
        self.saved.append(deployment)
        self.deployment = deployment
        return True


class DeploymentSchedulerStub:
    def __init__(self):
        self.scheduled = []

    async def schedule(self, message, *, available_at=None):
        self.scheduled.append(
            (
                UUID(message.payload["deployment_id"]),
                message.payload["generation"],
                message.topic,
                available_at,
            )
        )


class EnvironmentRepositoryStub:
    def __init__(self, environment):
        self.environment = environment
        self.saved = []

    async def get(self, *, project_id, instance_id):
        if self.environment is None or (project_id, instance_id) != (
            self.environment.project_id,
            self.environment.id,
        ):
            return None
        return self.environment

    async def save(self, environment):
        self.saved.append(environment)
        self.environment = environment
        return True


def _environment(deployment_id: UUID) -> EnvironmentInstance:
    project_id, instance_id = uuid4(), uuid4()
    definition = Environment(uuid4(), project_id, EnvironmentName("preview"))
    now = NOW - timedelta(minutes=1)
    environment = EnvironmentInstance.request(
        instance_id=instance_id,
        project_id=project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=None,
        source_revision=None,
        resources=(),
        deployments=(EnvironmentDependency(deployment_id, project_id, instance_id),),
        now=now,
        expires_at=now + timedelta(hours=1),
    ).start_preparation(generation=1, now=now)
    return environment.confirm_deployment_ready(
        generation=environment.generation,
        deployment_id=deployment_id,
        project_id=project_id,
        environment_id=instance_id,
        now=now,
    )


def test_delete_deployment_persists_desired_state_and_schedules_cleanup():
    deployment_id = uuid4()
    environment = _environment(deployment_id)
    deployment = DeploymentStub(
        deployment_id,
        ApplicationDeploymentStatus.READY,
        environment.project_id,
        environment.id,
    )
    repository = DeploymentRepositoryStub(deployment)
    environments = EnvironmentRepositoryStub(environment)
    scheduler = DeploymentSchedulerStub()
    handler = DeleteApplicationDeploymentHandler(repository, environments, scheduler)

    result = asyncio.run(
        handler.execute(
            DeleteApplicationDeploymentCommand(
                project_id=environment.project_id,
                deployment_id=deployment.id,
            )
        )
    )

    assert result.deployment_id == deployment.id
    assert result.status is ApplicationDeploymentStatus.DELETING
    assert result.generation == 2
    assert repository.saved == [repository.deployment]
    assert scheduler.scheduled == [(deployment.id, 2, "application.deploy.v1", NOW)]
    assert environments.environment.status.value == "failed"
    assert not environments.environment.ready_deployment_ids


@pytest.mark.parametrize(
    "status", [ApplicationDeploymentStatus.DELETING, ApplicationDeploymentStatus.DELETED]
)
def test_delete_deployment_is_idempotent_for_cleanup_states(status):
    deployment_id = uuid4()
    environment = _environment(deployment_id).request_cleanup(now=NOW)
    if status is ApplicationDeploymentStatus.DELETED:
        environment = environment.confirm_deployment_cleanup(
            generation=environment.generation,
            deployment_id=deployment_id,
            project_id=environment.project_id,
            environment_id=environment.id,
            absent=True,
            now=NOW,
        )
    deployment = DeploymentStub(
        deployment_id,
        status,
        environment.project_id,
        environment.id,
    )
    repository = DeploymentRepositoryStub(deployment)
    environments = EnvironmentRepositoryStub(environment)
    scheduler = DeploymentSchedulerStub()
    handler = DeleteApplicationDeploymentHandler(repository, environments, scheduler)

    result = asyncio.run(
        handler.execute(
            DeleteApplicationDeploymentCommand(
                project_id=environment.project_id,
                deployment_id=deployment.id,
            )
        )
    )

    assert result.status is status
    assert repository.saved == []
    assert scheduler.scheduled == []
    assert environments.saved == []


def test_delete_deployment_hides_missing_target():
    repository = DeploymentRepositoryStub(None)
    handler = DeleteApplicationDeploymentHandler(
        repository,
        EnvironmentRepositoryStub(None),
        DeploymentSchedulerStub(),
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            handler.execute(
                DeleteApplicationDeploymentCommand(project_id=uuid4(), deployment_id=uuid4())
            )
        )

    assert error.value.kind == "not_found"
