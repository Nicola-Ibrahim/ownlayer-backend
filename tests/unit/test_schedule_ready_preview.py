"""Backend atomically creates preview deployments from durable build results."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from hub.application.delivery.deployments.schedule_ready_preview import (
    ScheduleReadyPreviewCommand,
    ScheduleReadyPreviewHandler,
)
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.domain.delivery.application_deployment import ApplicationDeploymentCapacity
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
    RuntimeVariable,
)
from hub.domain.environments.instance import EnvironmentInstance
from ownlayer_contracts.delivery import PreviewDeploymentScheduleRequest
from tests.unit.test_request_application_deployment import configured

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)


class Builds:
    def __init__(self, build) -> None:
        self.build = build

    async def get_in_project(self, *, project_id, build_id):
        if (self.build.project_id, self.build.id) == (project_id, build_id):
            return self.build
        return None


class Deployments:
    def __init__(self, target) -> None:
        self.target = target
        self.items = {}
        self.added = []

    async def get(self, *, project_id, deployment_id):
        item = self.items.get(deployment_id)
        if item is not None and item.project_id == project_id:
            return item
        return None

    async def current_time(self):
        return NOW

    async def lock_capacity(self, *, target_id, capacity):
        assert target_id == self.target.id
        assert capacity == self.target.capacity
        return ApplicationDeploymentCapacity(0, 0, 0, capacity)

    async def add(self, deployment):
        self.items[deployment.id] = deployment
        self.added.append(deployment)


class Environments:
    def __init__(self, instance) -> None:
        self.instance = instance

    async def get(self, *, project_id, instance_id):
        if (self.instance.project_id, self.instance.id) == (project_id, instance_id):
            return self.instance
        return None

    async def save(self, instance):
        self.instance = instance
        return True


class Outbox:
    def __init__(self) -> None:
        self.messages = []

    async def schedule(self, message, *, available_at=None):
        self.messages.append((message, available_at))


def _handler():
    project, initial, build, target = configured()
    specification = DeploymentSpecification(
        service_name="service",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=536870912),
        dependencies=(),
        environment=(RuntimeVariable(name="LOG_LEVEL", public_value="info"),),
        preview_enabled=True,
        preview_lifetime_hours=4,
        target_id=target.id,
    )
    instance = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=project.id,
        definition=project.environments[0],
        owner_id=initial.owner_id,
        source_repository_id=build.repository_id,
        source_revision=build.source_revision,
        build_id=build.id,
        pull_request_number=42,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=4),
        deployment_specification=specification,
    )
    instance = instance.start_build(generation=instance.generation, now=NOW + timedelta(seconds=1))
    instance = instance.confirm_build_ready(build_id=build.id, now=NOW + timedelta(seconds=3))
    deployments = Deployments(target)
    environments = Environments(instance)
    outbox = Outbox()
    handler = ScheduleReadyPreviewHandler(
        Builds(build),
        deployments,
        environments,
        ApprovedResourceCatalog(targets=(target,)),
        outbox,
    )
    request = PreviewDeploymentScheduleRequest(
        project_id=project.id,
        environment_id=instance.id,
        build_id=build.id,
    )
    return handler, request, deployments, environments, outbox


def test_preview_is_accepted_in_backend_and_deployment_message_is_durable():
    handler, request, deployments, environments, outbox = _handler()

    scheduled = asyncio.run(handler.execute(ScheduleReadyPreviewCommand(request=request)))

    assert scheduled.environment_id == request.environment_id
    assert scheduled.build_id == request.build_id
    assert len(deployments.added) == 1
    assert environments.instance.deployment_ids == (scheduled.deployment_id,)
    assert len(outbox.messages) == 1
    assert outbox.messages[0][0].topic == "application.deploy.v1"


def test_duplicate_preview_schedule_is_idempotent_and_does_not_duplicate_outbox():
    handler, request, deployments, _environments, outbox = _handler()
    command = ScheduleReadyPreviewCommand(request=request)

    first = asyncio.run(handler.execute(command))
    second = asyncio.run(handler.execute(command))

    assert first == second
    assert len(deployments.added) == 1
    assert len(outbox.messages) == 1
