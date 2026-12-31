"""Domain fixtures shared by deployment result and provider tests."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from hub.domain.delivery.application_deployment import ApplicationDeployment
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.delivery.target import ApplicationDeploymentTarget
from hub.domain.environments.instance import (
    EnvironmentDependency,
    EnvironmentInstance,
)
from hub.domain.projects.environment import Environment, EnvironmentName
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


def requested_deployment() -> ApplicationDeployment:
    project_id, repository_id = uuid4(), uuid4()
    target = InfrastructureTarget(
        id="deployment-target",
        name="Remote workload target",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset(
            {TargetCapability.IMAGE_BUILD, TargetCapability.CONTAINER_DEPLOYMENT}
        ),
        available=True,
        configuration_reference="BACKEND_DEPLOYMENT_DOCKER_URL",
        capacity=Capacity(10, 10000, 10_000_000_000, 100_000_000_000),
    )
    deployment_target = ApplicationDeploymentTarget(
        id=target.id,
        name=target.name,
        maximum_resources=target.capacity.resources,
        maximum_cpu_millis=target.capacity.cpu_millis,
        maximum_memory_bytes=target.capacity.memory_bytes,
        maximum_storage_bytes=target.capacity.storage_bytes,
        available=target.available,
    )
    build = ImageBuild.accept(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=repository_id,
        target=target,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
    )
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=build.id,
        project_id=project_id,
        repository_id=repository_id,
        source_revision=build.source_revision,
        configuration_digest=build.configuration_digest,
        architecture=build.architecture,
        registry="registry.example.test",
        image_repository=f"projects/{project_id.hex}/service",
        digest="sha256:" + "b" * 64,
        created_at=NOW + timedelta(seconds=2),
    )
    build = build.apply_worker_result(
        generation=build.generation,
        expected_version=build.version,
        attempt=1,
        outcome="succeeded",
        started_at=NOW + timedelta(seconds=1),
        completed_at=NOW + timedelta(seconds=3),
        artifact=artifact,
    )
    specification = DeploymentSpecification(
        service_name="service",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=536870912),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id=target.id,
    )
    return ApplicationDeployment.request(
        deployment_id=uuid4(),
        environment_id=uuid4(),
        environment_project_id=project_id,
        build=build,
        target=deployment_target,
        specification=specification,
        now=NOW + timedelta(seconds=4),
    )


def preparing_environment(deployment: ApplicationDeployment) -> EnvironmentInstance:
    definition = Environment(uuid4(), deployment.project_id, EnvironmentName("preview"))
    environment = EnvironmentInstance.request(
        instance_id=deployment.environment_id,
        project_id=deployment.project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=deployment.repository_id,
        source_revision=deployment.artifact.source_revision,
        resources=(),
        deployments=(
            EnvironmentDependency(deployment.id, deployment.project_id, deployment.environment_id),
        ),
        now=deployment.created_at,
        expires_at=deployment.created_at + timedelta(hours=4),
    )
    return environment.start_preparation(
        generation=environment.generation,
        now=deployment.created_at + timedelta(seconds=1),
    )
