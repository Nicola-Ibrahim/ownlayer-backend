import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from hub.application.delivery.deployments.request_preview_application_deployment import (
    ApplicationDeploymentVariableInput,
    RequestPreviewApplicationDeploymentCommand,
    RequestPreviewApplicationDeploymentHandler,
)
from hub.application.interfaces.delivery import ApplicationDeploymentRequestAttempt
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentCapacity,
    ApplicationDeploymentStatus,
)
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import DatabaseDependency
from hub.domain.environments.instance import EnvironmentDependency, EnvironmentInstance
from hub.domain.errors import ResourceQuotaExceeded
from hub.domain.projects.environment import Environment, EnvironmentName
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from identity.contracts import AuthenticatedPrincipal

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


def configured() -> tuple[Project, EnvironmentInstance, ImageBuild, InfrastructureTarget]:
    project_id, repository_id, owner_id = uuid4(), uuid4(), uuid4()
    environment = Environment(uuid4(), project_id, EnvironmentName("preview"))
    project = Project.register(
        project_id=project_id,
        organization_id=uuid4(),
        name=ProjectName("service"),
        environment_names=(EnvironmentName("preview"),),
        environment_ids=(environment.id,),
    )
    instance = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=project_id,
        definition=environment,
        owner_id=owner_id,
        source_repository_id=repository_id,
        source_revision=SourceRevision("a" * 40),
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=24),
    )
    build_target = InfrastructureTarget(
        id="builder",
        name="Builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="builder",
        capacity=Capacity(10, 8000, 8_000_000_000, 50_000_000_000),
    )
    build = ImageBuild.accept(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=repository_id,
        target=build_target,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
    )
    token = uuid4()
    build = build.start(
        generation=build.generation,
        provider_reference=f"build:{build.id}",
        claim_token=token,
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=1),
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
        image_repository=f"projects/{project_id.hex}/api",
        digest="sha256:" + "b" * 64,
        created_at=NOW + timedelta(seconds=2),
    )
    build = build.succeed(
        generation=build.generation,
        claim_token=token,
        artifact=artifact,
        now=NOW + timedelta(seconds=3),
    )
    target = InfrastructureTarget(
        id="workload",
        name="Workload",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.CONTAINER_DEPLOYMENT}),
        available=True,
        configuration_reference="deployment",
        capacity=Capacity(10, 8000, 8_000_000_000, 100_000_000_000),
    )
    return project, instance, build, target


class Stores:
    def __init__(self, project, instance, build, capacity):
        self.added = []
        self.scheduled = []
        self.idempotent = {}
        self.project_repository = ProjectStore(project)
        self.build_repository = BuildStore(build)
        self.environment_repository = EnvironmentStore(instance)
        self.deployment_repository = DeploymentStore(self, capacity)

    async def schedule(self, message, *, available_at=None):
        self.scheduled.append(
            (UUID(message.payload["deployment_id"]), message.payload["generation"], available_at)
        )


class ProjectStore:
    def __init__(self, project):
        self.project = project

    async def get(self, project_id):
        return self.project if self.project.id == project_id else None


class BuildStore:
    def __init__(self, build):
        self.build = build

    async def get(self, *, project_id, repository_id, build_id):
        if (project_id, repository_id, build_id) == (
            self.build.project_id,
            self.build.repository_id,
            self.build.id,
        ):
            return self.build
        return None

    async def get_in_project(self, *, project_id, build_id):
        if (project_id, build_id) == (self.build.project_id, self.build.id):
            return self.build
        return None


class EnvironmentStore:
    def __init__(self, instance):
        self.instance = instance

    async def get(self, *, project_id, instance_id):
        if self.instance.project_id == project_id and self.instance.id == instance_id:
            return self.instance
        return None

    async def save(self, instance):
        self.instance = instance
        return True


class DeploymentStore:
    def __init__(self, stores, capacity):
        self.stores = stores
        self.capacity = capacity

    async def lock_capacity(self, *, target_id, capacity):
        assert target_id == "workload"
        assert capacity.resources == 10
        return self.capacity

    async def current_time(self):
        return NOW + timedelta(minutes=1)

    async def add(self, deployment):
        self.stores.added.append(deployment)

    async def find_idempotent_request(self, *, project_id, requester_id, kind, key):
        return self.stores.idempotent.get((project_id, requester_id, kind, key))

    async def add_idempotent_request(
        self, *, deployment, requester_id, kind, key, request_fingerprint=None
    ):
        scope = (deployment.project_id, requester_id, kind, key)
        existing = self.stores.idempotent.get(scope)
        if existing is not None:
            return existing
        self.stores.added.append(deployment)
        accepted = ApplicationDeploymentRequestAttempt(
            deployment, False, request_fingerprint=request_fingerprint
        )
        self.stores.idempotent[scope] = ApplicationDeploymentRequestAttempt(
            deployment, True, request_fingerprint=request_fingerprint
        )
        return accepted


def handler_for(project, instance, build, target, capacity=None):
    if capacity is None:
        capacity = ApplicationDeploymentCapacity(0, 0, 0, target.capacity)
    stores = Stores(project, instance, build, capacity)
    catalog = ApprovedResourceCatalog(targets=(target,))
    handler = RequestPreviewApplicationDeploymentHandler(
        builds=stores.build_repository,
        deployments=stores.deployment_repository,
        environments=stores.environment_repository,
        projects=stores.project_repository,
        outbox=stores,
        catalog=catalog,
        principal=AuthenticatedPrincipal(uuid4(), uuid4()),
    )
    return handler, stores


def command(project, instance, build, target):
    return RequestPreviewApplicationDeploymentCommand(
        project_id=project.id,
        build_id=build.id,
        environment_id=instance.id,
        target_id=target.id,
        service_name="api",
        port=8000,
        health_check_path="/health",
        cpu_millis=500,
        memory_bytes=536_870_912,
        idempotency_key="preview-deployment-1",
    )


def test_request_deployment_persists_aggregate_association_and_outbox_schedule():
    project, instance, build, target = configured()
    handler, stores = handler_for(project, instance, build, target)

    accepted = asyncio.run(handler.execute(command(project, instance, build, target)))

    assert accepted.status is ApplicationDeploymentStatus.REQUESTED
    assert accepted.environment_id == instance.id
    assert stores.added[0].build_id == build.id
    assert stores.environment_repository.instance.deployment_ids == (accepted.deployment_id,)
    assert stores.environment_repository.instance.status.value == "preparing"
    assert stores.scheduled == [(accepted.deployment_id, 1, NOW + timedelta(minutes=1))]


def test_repeated_deployment_request_replays_without_duplicate_side_effects():
    project, instance, build, target = configured()
    handler, stores = handler_for(project, instance, build, target)
    request = command(project, instance, build, target)

    first = asyncio.run(handler.execute(request))
    replay = asyncio.run(handler.execute(request))

    assert replay.replayed
    assert replay.deployment_id == first.deployment_id
    assert len(stores.added) == 1
    assert len(stores.scheduled) == 1
    assert stores.environment_repository.instance.deployment_ids == (first.deployment_id,)


def test_concurrent_replay_resolves_after_capacity_lock_before_capacity_check():
    project, instance, build, target = configured()
    handler, stores = handler_for(project, instance, build, target)
    request = command(project, instance, build, target)
    accepted = asyncio.run(handler.execute(request))
    original_instance = instance
    stores.environment_repository.instance = original_instance
    stores.deployment_repository.capacity = ApplicationDeploymentCapacity(
        target.capacity.resources, 0, 0, target.capacity
    )
    original_find = stores.deployment_repository.find_idempotent_request
    find_count = 0

    async def miss_until_capacity_lock(**kwargs):
        nonlocal find_count
        find_count += 1
        if find_count == 1:
            return None
        return await original_find(**kwargs)

    stores.deployment_repository.find_idempotent_request = miss_until_capacity_lock
    replay = asyncio.run(handler.execute(request))

    assert replay.replayed
    assert replay.deployment_id == accepted.deployment_id
    assert len(stores.added) == 1
    assert len(stores.scheduled) == 1


def test_deployment_idempotency_key_rejects_a_different_payload():
    project, instance, build, target = configured()
    handler, stores = handler_for(project, instance, build, target)
    request = command(project, instance, build, target)
    asyncio.run(handler.execute(request))
    conflicting = request.model_copy(update={"port": 9000})

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(conflicting))

    assert failure.value.code == "idempotency_conflict"
    assert len(stores.added) == 1
    assert len(stores.scheduled) == 1


def test_request_deployment_persists_public_runtime_variables_without_returning_them():
    project, instance, build, target = configured()
    handler, stores = handler_for(project, instance, build, target)
    deployment_command = command(project, instance, build, target).model_copy(
        update={
            "environment": (
                ApplicationDeploymentVariableInput(
                    name="PUBLIC_ENDPOINT", public_value="https://api.test"
                ),
            )
        }
    )

    accepted = asyncio.run(handler.execute(deployment_command))

    assert stores.added[0].specification.environment[0].name == "PUBLIC_ENDPOINT"
    assert stores.added[0].specification.environment[0].public_value == "https://api.test"
    assert "https://api.test" not in accepted.model_dump_json()
    assert "https://api.test" not in repr(deployment_command)


def test_request_deployment_rejects_exhausted_target_capacity_before_writes():
    project, instance, build, target = configured()
    handler, stores = handler_for(
        project,
        instance,
        build,
        target,
        ApplicationDeploymentCapacity(target.capacity.resources, 0, 0, target.capacity),
    )

    with pytest.raises(ResourceQuotaExceeded):
        asyncio.run(handler.execute(command(project, instance, build, target)))

    assert stores.added == []
    assert stores.environment_repository.instance.status.value == "requested"
    assert stores.scheduled == []


@pytest.mark.parametrize(
    "active_cpu_millis,active_memory_bytes",
    [(7_600, 0), (0, 7_600_000_000)],
)
def test_request_deployment_reserves_aggregate_cpu_and_memory_capacity(
    active_cpu_millis, active_memory_bytes
):
    project, instance, build, target = configured()
    capacity = ApplicationDeploymentCapacity(
        0,
        active_cpu_millis,
        active_memory_bytes,
        target.capacity,
    )
    handler, stores = handler_for(project, instance, build, target, capacity)

    with pytest.raises(ResourceQuotaExceeded):
        asyncio.run(handler.execute(command(project, instance, build, target)))

    assert stores.added == []
    assert stores.environment_repository.instance.status.value == "requested"
    assert stores.scheduled == []


def test_request_deployment_waits_until_environment_resources_are_ready():
    project, instance, build, target = configured()
    resource_id = uuid4()
    instance = instance.include_resource(
        EnvironmentDependency(resource_id, project.id, instance.id), now=NOW
    )
    handler, stores = handler_for(project, instance, build, target)

    with pytest.raises(HubApplicationError, match="dependencies must be ready") as error:
        asyncio.run(handler.execute(command(project, instance, build, target)))

    assert error.value.code == "environment_dependencies_not_ready"
    assert stores.added == []
    assert stores.scheduled == []


def test_request_deployment_scopes_database_dependency_to_its_environment_resource():
    project, _instance, build, target = configured()
    resource_id = uuid4()
    instance_id = uuid4()
    instance = EnvironmentInstance.request(
        instance_id=instance_id,
        project_id=project.id,
        definition=project.environments[0],
        owner_id=uuid4(),
        source_repository_id=build.repository_id,
        source_revision=build.source_revision,
        build_id=build.id,
        database_version="16",
        resources=(EnvironmentDependency(resource_id, project.id, instance_id),),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=4),
    )
    instance = instance.start_build(generation=instance.generation, now=NOW + timedelta(seconds=1))
    instance = instance.confirm_build_ready(build_id=build.id, now=NOW + timedelta(seconds=4))
    instance = instance.confirm_resource_ready(
        generation=instance.generation,
        resource_id=resource_id,
        project_id=project.id,
        environment_id=instance.id,
        now=NOW + timedelta(seconds=5),
    )
    assert instance.status.value == "ready"
    handler, stores = handler_for(project, instance, build, target)

    accepted = asyncio.run(handler.execute(command(project, instance, build, target)))

    deployment = stores.added[0]
    assert deployment.specification.dependencies == (DatabaseDependency("postgres", "16"),)
    assert deployment.specification.environment[0].name == "DATABASE_URL"
    assert deployment.specification.environment[0].secret_reference is not None
    assert deployment.specification.environment[0].secret_reference.id == resource_id
    assert stores.environment_repository.instance.status.value == "preparing"
    assert accepted.deployment_id == deployment.id
