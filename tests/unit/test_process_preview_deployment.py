"""Durable preview plans become deployments only after prerequisites are ready."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid4, uuid5

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentCapacity,
)
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuild, ImageBuildStatus
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
    RuntimeVariable,
)
from hub.domain.environments.instance import (
    EnvironmentDependency,
    EnvironmentInstance,
    EnvironmentInstanceStatus,
)
from hub.domain.errors import TransitionViolation
from hub.domain.projects.environment import Environment, EnvironmentName
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from worker.errors import WorkerFailure
from worker.jobs.deployments.contracts import PreviewApplicationDeploymentScheduled
from worker.jobs.deployments.preview import (
    DeployPreviewJob,
)

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


class Repositories:
    def __init__(self, environment, build):
        self.environment = environment
        self.build = build
        self.deployments = {}
        self.scheduled = []

    async def schedule(self, *, project_id, environment_id, build_id, target):
        environment = self.environment
        if (
            project_id != environment.project_id
            or environment_id != environment.id
            or build_id != environment.build_id
            or environment.source_repository_id is None
            or environment.deployment_specification is None
        ):
            return None
        build = self.build
        if (build.project_id, build.repository_id, build.id) != (
            project_id,
            environment.source_repository_id,
            build_id,
        ):
            return None
        if build.source_revision != environment.source_revision:
            try:
                self.environment = environment.fail(
                    generation=environment.generation,
                    failure_code="preview_build_mismatch",
                    now=NOW + timedelta(seconds=5),
                )
            except TransitionViolation:
                return None
            return None
        if build.status is not ImageBuildStatus.SUCCEEDED:
            return None
        deployment_id = uuid5(
            NAMESPACE_URL,
            f"developers-hub:preview-deployment:{environment.id}:{build.id}",
        )
        existing = self.deployments.get(deployment_id)
        if existing is not None:
            if (
                existing.environment_id != environment.id
                or existing.build_id != build.id
                or existing.specification != environment.deployment_specification
            ):
                return None
            return PreviewApplicationDeploymentScheduled(
                deployment_id=existing.id,
                environment_id=environment.id,
                status=existing.status,
                generation=existing.generation,
            )
        if not environment.preview_deployment_is_ready:
            return None
        if environment.deployment_specification.target_id != target.id:
            raise WorkerFailure(
                "deployment_target_unavailable", "Target mismatch", kind="unavailable"
            )
        ApplicationDeploymentCapacity(0, 0, 0, target.capacity).require_available(
            environment.deployment_specification.resources
        )
        now = NOW + timedelta(seconds=5)
        if now >= environment.expires_at:
            return None
        deployment = ApplicationDeployment.request(
            deployment_id=deployment_id,
            environment_id=environment.id,
            environment_project_id=environment.project_id,
            build=build,
            target=target,
            specification=environment.deployment_specification,
            now=now,
        )
        self.environment = environment.include_deployment(
            EnvironmentDependency(deployment.id, environment.project_id, environment.id), now=now
        )
        self.deployments[deployment.id] = deployment
        self.scheduled.append((deployment.id, deployment.generation, now))
        return PreviewApplicationDeploymentScheduled(
            deployment_id=deployment.id,
            environment_id=environment.id,
            status=deployment.status,
            generation=deployment.generation,
        )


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
    build = ImageBuild.accept(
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
    handler = DeployPreviewJob(repositories, target)
    return handler, repositories, instance, build


def test_ready_preview_plan_creates_and_schedules_one_durable_deployment():
    handler, repositories, environment, build = configured()
    assert environment.preview_deployment_is_ready

    accepted = asyncio.run(
        handler.execute(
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
        handler.execute(
            project_id=environment.project_id,
            environment_id=environment.id,
            build_id=build.id,
        )
    )

    replay = asyncio.run(
        handler.execute(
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
        handler.execute(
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
        handler.execute(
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
