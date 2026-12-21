"""Durable preview plans become deployments only after prerequisites are ready."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from hub.application.environments.process_preview_deployment import (
    ProcessPreviewDeploymentHandler,
)
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.build import Build
from hub.domain.delivery.deployment import DeploymentCapacity
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
    RuntimeVariable,
)
from hub.domain.environments.instance import EnvironmentInstance, EnvironmentInstanceStatus
from hub.domain.projects.environment import Environment, EnvironmentName
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


class Repositories:
    def __init__(self, environment, build):
        self.environment = environment
        self.build = build
        self.deployments = {}
        self.scheduled = []

    async def get(self, *, project_id, **identifiers):
        if "instance_id" in identifiers:
            if (project_id, identifiers["instance_id"]) == (
                self.environment.project_id,
                self.environment.id,
            ):
                return self.environment
            return None
        if "repository_id" in identifiers:
            build = self.build
            if (project_id, identifiers["repository_id"], identifiers["build_id"]) == (
                build.project_id,
                build.repository_id,
                build.id,
            ):
                return build
            return None
        if project_id != self.environment.project_id:
            return None
        return self.deployments.get(identifiers["deployment_id"])

    async def lock_capacity(self, *, target_id, capacity):
        assert target_id == "runtime-target"
        assert capacity.resources == 5
        return DeploymentCapacity(0, 0, 0, capacity)

    async def current_time(self):
        return NOW + timedelta(seconds=5)

    async def add(self, deployment):
        self.deployments[deployment.id] = deployment

    async def save(self, environment):
        self.environment = environment
        return True

    async def schedule(self, message, *, available_at=None):
        self.scheduled.append((message.deployment_id, message.generation, available_at))


def configured():
    project_id, repository_id, owner_id, definition_id, build_id = (uuid4() for _ in range(5))
    source = SourceRevision("a" * 40)
    build_target = InfrastructureTarget(
        id="builder",
        name="Builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="builder",
        capacity=Capacity(5, 8000, 8_000_000_000, 0),
    )
    build = Build.accept(
        build_id=build_id,
        project_id=project_id,
        repository_id=repository_id,
        target=build_target,
        source_revision=source,
        architecture="linux_amd64",
        now=NOW,
    )
    build = build.start(
        generation=build.generation,
        provider_reference=f"build:{build.id}",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=2),
        now=NOW + timedelta(seconds=1),
    )
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=build.id,
        project_id=project_id,
        repository_id=repository_id,
        source_revision=source,
        configuration_digest=build.configuration_digest,
        architecture=build.architecture,
        registry="registry.example.test",
        image_repository="projects/service",
        digest="sha256:" + "b" * 64,
        created_at=NOW + timedelta(seconds=2),
    )
    build = build.succeed(
        generation=build.generation,
        claim_token=build.claim_token,
        artifact=artifact,
        now=NOW + timedelta(seconds=3),
    )
    target = InfrastructureTarget(
        id="runtime-target",
        name="Runtime",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.CONTAINER_DEPLOYMENT}),
        available=True,
        configuration_reference="runtime",
        capacity=Capacity(5, 4000, 4_000_000_000, 0),
    )
    spec = DeploymentSpecification(
        service_name="service",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health/ready"),
        resources=ApplicationResources(500, 536870912),
        dependencies=(),
        environment=(RuntimeVariable(name="LOG_LEVEL", public_value="info"),),
        preview_enabled=True,
        preview_lifetime_hours=4,
        target_id=target.id,
    )
    instance_id = uuid4()
    instance = EnvironmentInstance.request(
        instance_id=instance_id,
        project_id=project_id,
        definition=Environment(definition_id, project_id, EnvironmentName("preview")),
        owner_id=owner_id,
        source_repository_id=repository_id,
        source_revision=source,
        build_id=build.id,
        pull_request_number=42,
        deployment_specification=spec,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=4),
    )
    instance = instance.start_build(generation=instance.generation, now=NOW + timedelta(seconds=1))
    instance = instance.confirm_build_ready(build_id=build.id, now=NOW + timedelta(seconds=3))
    repositories = Repositories(instance, build)
    handler = ProcessPreviewDeploymentHandler(
        builds=repositories,
        deployments=repositories,
        environments=repositories,
        outbox=repositories,
        target=target,
    )
    return handler, repositories, instance, build


def test_ready_preview_plan_creates_and_schedules_one_durable_deployment():
    handler, repositories, environment, build = configured()
    assert environment.preview_deployment_is_ready

    accepted = asyncio.run(
        handler.process(
            project_id=environment.project_id,
            environment_id=environment.id,
            build_id=build.id,
        )
    )

    assert accepted is not None
    assert accepted.environment_id == environment.id
    assert accepted.status.value == "requested"
    assert repositories.environment.deployment_ids == (accepted.deployment_id,)
    assert not repositories.environment.preview_deployment_is_ready
    assert repositories.scheduled == [(accepted.deployment_id, 1, NOW + timedelta(seconds=5))]


def test_replayed_preview_handoff_returns_existing_deployment_without_scheduling_again():
    handler, repositories, environment, build = configured()
    first = asyncio.run(
        handler.process(
            project_id=environment.project_id,
            environment_id=environment.id,
            build_id=build.id,
        )
    )

    replay = asyncio.run(
        handler.process(
            project_id=environment.project_id,
            environment_id=environment.id,
            build_id=build.id,
        )
    )

    assert replay == first
    assert len(repositories.deployments) == 1
    assert len(repositories.scheduled) == 1


def test_preview_handoff_waits_for_resource_readiness():
    handler, repositories, environment, build = configured()
    resource_id = uuid4()
    waiting = replace(
        environment,
        resource_ids=(resource_id,),
        ready_resource_ids=frozenset(),
    )
    repositories.environment = waiting
    assert not waiting.preview_deployment_is_ready

    accepted = asyncio.run(
        handler.process(
            project_id=environment.project_id,
            environment_id=environment.id,
            build_id=build.id,
        )
    )

    assert accepted is None
    assert repositories.deployments == {}
    assert repositories.scheduled == []


def test_preview_handoff_fails_environment_when_build_revision_does_not_match():
    handler, repositories, environment, build = configured()
    repositories.environment = replace(
        environment,
        source_revision=SourceRevision("c" * 40),
    )

    accepted = asyncio.run(
        handler.process(
            project_id=environment.project_id,
            environment_id=environment.id,
            build_id=build.id,
        )
    )

    assert accepted is None
    assert repositories.environment.status is EnvironmentInstanceStatus.FAILED
    assert repositories.environment.failure_code == "preview_build_mismatch"
    assert repositories.deployments == {}
    assert repositories.scheduled == []
