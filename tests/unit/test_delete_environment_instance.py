import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

from hub.application.environments.delete_instance import (
    DeleteEnvironmentInstanceCommand,
    DeleteEnvironmentInstanceHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.image_build import ImageBuildStatus
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.environments.instance import (
    EnvironmentDependency,
    EnvironmentInstance,
)
from hub.domain.projects.environment import Environment, EnvironmentName
from tests.unit.test_application_deployment_worker import NOW, requested_deployment
from tests.unit.test_image_build_worker import build as queued_build


class EnvironmentRepositoryFake:
    def __init__(self, instance):
        self.instance = instance
        self.saved = None

    async def get(self, *, project_id, instance_id):
        assert project_id == self.instance.project_id
        assert instance_id == self.instance.id
        return self.instance

    async def current_time(self):
        return NOW + timedelta(seconds=10)

    async def save(self, instance):
        self.saved = instance
        return True


class ResourceRepositoryFake:
    def __init__(self, resource=None):
        self.resource = resource

    async def get_for_update(self, **_kwargs):
        if self.resource is None:
            raise AssertionError("No resource dependencies are configured")
        return self.resource


class BuildRepositoryFake:
    def __init__(self, build=None):
        self.build = build
        self.saved = None

    async def get(self, **_kwargs):
        return self.build

    async def current_time(self):
        return NOW + timedelta(seconds=10)

    async def save(self, _build):
        self.saved = _build
        return True


class DeploymentRepositoryFake:
    def __init__(self, deployment):
        self.deployment = deployment
        self.saved = None

    async def get(self, **_kwargs):
        return self.deployment

    async def save(self, deployment):
        self.saved = deployment
        return True


class DeploymentSchedulerFake:
    def __init__(self):
        self.scheduled = []

    async def schedule(self, message, *, available_at=None):
        self.scheduled.append(
            (UUID(message.payload["deployment_id"]), message.payload["generation"], available_at)
        )


class ResourceSchedulerFake:
    def __init__(self):
        self.scheduled = []

    async def schedule(self, message, *, available_at=None):
        self.scheduled.append((UUID(message.payload["operation_id"]), available_at))


def _environment(deployment):
    return EnvironmentInstance.request(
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
        now=NOW,
        expires_at=datetime(2026, 12, 12, 13, tzinfo=UTC),
    )


def test_delete_environment_atomically_requests_child_deployment_cleanup():
    deployment = requested_deployment()
    instance = _environment(deployment)
    environments = EnvironmentRepositoryFake(instance)
    deployments = DeploymentRepositoryFake(deployment)
    scheduler = DeploymentSchedulerFake()
    handler = DeleteEnvironmentInstanceHandler(
        environments,
        BuildRepositoryFake(),
        ResourceRepositoryFake(),
        deployments,
        scheduler,
    )

    result = asyncio.run(
        handler.execute(
            DeleteEnvironmentInstanceCommand(
                project_id=instance.project_id, instance_id=instance.id
            )
        )
    )

    assert result.environment_id == instance.id
    assert result.status.value == "deleting"
    assert result.generation == 2
    assert environments.saved is not None
    assert environments.saved.pending_deployment_cleanup_ids == {deployment.id}
    assert deployments.saved.status.value == "deleting"
    assert scheduler.scheduled == [
        (deployment.id, deployments.saved.generation, NOW + timedelta(seconds=10))
    ]


def test_delete_environment_rejects_deployment_linked_to_another_instance():
    deployment = requested_deployment()
    instance = _environment(deployment)
    unrelated = replace(deployment, environment_id=uuid4())
    deployments = DeploymentRepositoryFake(unrelated)
    scheduler = DeploymentSchedulerFake()
    environments = EnvironmentRepositoryFake(instance)
    handler = DeleteEnvironmentInstanceHandler(
        environments,
        BuildRepositoryFake(),
        ResourceRepositoryFake(),
        deployments,
        scheduler,
    )

    try:
        asyncio.run(
            handler.execute(
                DeleteEnvironmentInstanceCommand(
                    project_id=instance.project_id,
                    instance_id=instance.id,
                )
            )
        )
    except HubApplicationError as error:
        assert error.kind == "not_found"
    else:
        raise AssertionError("An unrelated deployment must not join environment cleanup")

    assert deployments.saved is None
    assert scheduler.scheduled == []
    assert environments.saved is None


def test_delete_environment_does_not_cancel_a_build_with_a_different_source_revision():
    build = queued_build()
    definition = Environment(uuid4(), build.project_id, EnvironmentName("preview"))
    instance = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=build.project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=build.repository_id,
        source_revision=SourceRevision("b" * 40),
        build_id=build.id,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=1),
    )
    builds = BuildRepositoryFake(build)
    environments = EnvironmentRepositoryFake(instance)
    handler = DeleteEnvironmentInstanceHandler(
        environments,
        builds,
        ResourceRepositoryFake(),
        DeploymentRepositoryFake(None),
        DeploymentSchedulerFake(),
    )

    try:
        asyncio.run(
            handler.execute(
                DeleteEnvironmentInstanceCommand(
                    project_id=instance.project_id,
                    instance_id=instance.id,
                )
            )
        )
    except HubApplicationError as error:
        assert error.kind == "not_found"
    else:
        raise AssertionError("A build from another source revision must not be cancelled")

    assert builds.saved is None
    assert environments.saved is None


def test_delete_missing_environment_returns_not_found():
    class MissingEnvironmentRepository(EnvironmentRepositoryFake):
        async def get(self, **_kwargs):
            return None

    deployment = requested_deployment()
    instance = _environment(deployment)
    handler = DeleteEnvironmentInstanceHandler(
        MissingEnvironmentRepository(instance),
        BuildRepositoryFake(),
        ResourceRepositoryFake(),
        DeploymentRepositoryFake(deployment),
        DeploymentSchedulerFake(),
    )

    try:
        asyncio.run(
            handler.execute(
                DeleteEnvironmentInstanceCommand(
                    project_id=instance.project_id, instance_id=instance.id
                )
            )
        )
    except HubApplicationError as error:
        assert error.kind == "not_found"
    else:
        raise AssertionError("Expected an absent environment to return not-found")


def test_delete_environment_rejects_resource_from_a_different_definition():
    project_id, instance_id, resource_id = uuid4(), uuid4(), uuid4()
    definition = Environment(uuid4(), project_id, EnvironmentName("preview"))
    instance = EnvironmentInstance.request(
        instance_id=instance_id,
        project_id=project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=None,
        source_revision=None,
        resources=(EnvironmentDependency(resource_id, project_id, instance_id),),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=1),
    )
    resource = SimpleNamespace(
        id=resource_id,
        project_id=project_id,
        environment_id=uuid4(),
        status="ready",
    )
    scheduler = ResourceSchedulerFake()
    handler = DeleteEnvironmentInstanceHandler(
        EnvironmentRepositoryFake(instance),
        BuildRepositoryFake(),
        ResourceRepositoryFake(resource),
        DeploymentRepositoryFake(None),
        scheduler,
    )

    try:
        asyncio.run(
            handler.execute(
                DeleteEnvironmentInstanceCommand(
                    project_id=project_id,
                    instance_id=instance_id,
                )
            )
        )
    except HubApplicationError as error:
        assert error.kind == "not_found"
    else:
        raise AssertionError("Cross-definition resources must not join environment cleanup")
    assert scheduler.scheduled == []


def test_delete_environment_cancels_an_unclaimed_build():
    build = queued_build()
    definition = Environment(uuid4(), build.project_id, EnvironmentName("preview"))
    instance = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=build.project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=build.repository_id,
        source_revision=build.source_revision,
        build_id=build.id,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=1),
    )
    environments = EnvironmentRepositoryFake(instance)
    builds = BuildRepositoryFake(build)
    handler = DeleteEnvironmentInstanceHandler(
        environments,
        builds,
        ResourceRepositoryFake(),
        DeploymentRepositoryFake(None),
        DeploymentSchedulerFake(),
    )

    result = asyncio.run(
        handler.execute(
            DeleteEnvironmentInstanceCommand(
                project_id=instance.project_id, instance_id=instance.id
            )
        )
    )

    assert builds.saved is not None
    assert builds.saved.status is ImageBuildStatus.CANCELLED
    assert result.status.value == "deleted"


def test_delete_environment_cancels_a_running_build_before_cleanup():
    build = queued_build()
    running = build.start(
        generation=build.generation,
        provider_reference=f"docker-build:{build.id}:1",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=1),
    )
    definition = Environment(uuid4(), running.project_id, EnvironmentName("preview"))
    instance = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=running.project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=running.repository_id,
        source_revision=running.source_revision,
        build_id=running.id,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=1),
    ).start_build(generation=1, now=NOW + timedelta(seconds=1))
    environments = EnvironmentRepositoryFake(instance)
    builds = BuildRepositoryFake(running)
    handler = DeleteEnvironmentInstanceHandler(
        environments,
        builds,
        ResourceRepositoryFake(),
        DeploymentRepositoryFake(None),
        DeploymentSchedulerFake(),
    )

    result = asyncio.run(
        handler.execute(
            DeleteEnvironmentInstanceCommand(
                project_id=instance.project_id, instance_id=instance.id
            )
        )
    )
    assert result.status.value == "deleted"
    assert builds.saved is not None
    assert builds.saved.status is ImageBuildStatus.CANCELLED
    assert environments.saved is not None
