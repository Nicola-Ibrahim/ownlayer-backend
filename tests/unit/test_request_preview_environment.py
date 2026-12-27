import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hub.application.environments.request_preview_environment import (
    PreviewDeploymentInput,
    PreviewDeploymentVariable,
    PreviewEnvironmentAcceptance,
    RequestPreviewEnvironmentCommand,
    RequestPreviewEnvironmentHandler,
    ResolvedPreviewSource,
)
from hub.application.interfaces.delivery import GitHubPullRequest
from hub.application.interfaces.source_control import (
    GitHubInstallation,
    RepositoryProviderAccess,
    RepositoryProviderContext,
)
from hub.application.resources.catalog import ApprovedResourceCatalog, PostgresOption
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.build import BuildStatus
from hub.domain.environments.instance import EnvironmentInstanceStatus
from hub.domain.projects.environment import EnvironmentName
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from identity.contracts import AuthenticatedPrincipal

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


class IntegrationStore:
    async def get_repository_provider_access(self, *, project_id, repository_id):
        del project_id, repository_id
        return RepositoryProviderAccess("owner/repo", GitHubInstallation(installation_id=456))

    async def get_repository_state(self, *, project_id, repository_id):
        self.connector_id = uuid4()
        return ConnectedRepository(
            id=repository_id,
            project_id=project_id,
            connection_id=self.connector_id,
            provider=SourceControlProvider.GITHUB,
            provider_repository_id="123",
            slug=RepositorySlug("owner/repo"),
            web_url="https://github.com/owner/repo",
            default_branch="main",
        )

    async def get_source_control_connection(self, *, project_id, connector_id):
        return SourceControlConnection(
            connector_id,
            project_id,
            SourceControlProvider.GITHUB,
            "owner",
            uuid4(),
            installation_id=456,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
        )

    async def get_installation(self, *, project_id, connector_id):
        return GitHubInstallation(installation_id=456)

    async def get_repository_provider_context(self, *, project_id, repository_id):
        self.scope = (project_id, repository_id)
        return RepositoryProviderContext(
            repository_slug="owner/repo",
            repository_connected=True,
            connector_connected=True,
            installation_id=456,
        )


class GitHub:
    def __init__(self, state="open", commit="a" * 40):
        self.state = state
        self.commit = commit
        self.calls = []

    async def get_pull_request(self, token, slug, number):
        self.calls.append((token, slug, number))
        return GitHubPullRequest(
            number=number,
            title="Preview",
            state=self.state,
            head_branch="feature/preview",
            head_commit_sha=self.commit,
            web_url="https://github.com/owner/repo/pull/42",
            created_at=NOW,
            updated_at=NOW,
        )


class Store:
    def __init__(self, project):
        self.project = project
        self.owner_id = None
        self.instances = {}
        self.builds = {}
        self.scheduled = []

    async def get_project(self, project_id):
        return self.project if self.project.id == project_id else None

    async def get_environment(self, *, project_id, instance_id):
        instance = self.instances.get(instance_id)
        return instance if instance is not None and instance.project_id == project_id else None

    async def preview_instances_for_pull_request(
        self, *, project_id, repository_id, pull_request_number
    ):
        return tuple(
            instance
            for instance in self.instances.values()
            if instance.project_id == project_id
            and instance.source_repository_id == repository_id
            and instance.pull_request_number == pull_request_number
            and instance.status is not EnvironmentInstanceStatus.DELETED
        )

    async def add_environment(self, instance):
        self.instances[instance.id] = instance

    async def current_time(self):
        return NOW

    async def lock_build_capacity(self, *, target_id, capacity):
        assert target_id == "build-target"
        return type("Capacity", (), {"require_available": lambda self: None})()

    async def get_build(self, *, project_id, repository_id, build_id):
        build = self.builds.get(build_id)
        if build is not None and (build.project_id, build.repository_id) == (
            project_id,
            repository_id,
        ):
            return build
        return None

    async def add_build(self, build):
        self.builds[build.id] = build

    async def schedule(self, message, *, available_at=None):
        self.scheduled.append((message.build_id, message.generation, available_at))


class ResourceRequestInputs:
    def __init__(self) -> None:
        self.commands = []
        self.resource_id = uuid4()

    async def execute(self, command, *, actor_id):
        del actor_id
        self.commands.append(command)
        return type("Accepted", (), {"resource_id": self.resource_id})()


def configured(state="open", commit="a" * 40):
    project_id, environment_id, user_id = uuid4(), uuid4(), uuid4()
    project = Project.register(
        project_id=project_id,
        organization_id=uuid4(),
        name=ProjectName("service"),
        environment_names=(EnvironmentName("preview"),),
        environment_ids=(environment_id,),
    )
    store = Store(project)
    target = InfrastructureTarget(
        id="build-target",
        name="Build target",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="build",
        capacity=Capacity(5, 8000, 8_000_000_000, 50_000_000_000),
    )
    deployment_target = InfrastructureTarget(
        id="runtime-target",
        name="Runtime target",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.CONTAINER_DEPLOYMENT}),
        available=True,
        configuration_reference="deployment",
        capacity=Capacity(5, 4000, 4_000_000_000, 0),
    )
    github = GitHub(state, commit)
    database_requests = ResourceRequestInputs()
    handler = PreviewEnvironmentAcceptance(
        projects=type(
            "Projects",
            (),
            {
                "get": store.get_project,
                "get_for_update": store.get_project,
            },
        )(),
        environments=type(
            "Environments",
            (),
            {
                "get": store.get_environment,
                "add": store.add_environment,
                "preview_instances_for_pull_request": store.preview_instances_for_pull_request,
            },
        )(),
        builds=type(
            "Builds",
            (),
            {
                "get": store.get_build,
                "add": store.add_build,
                "current_time": store.current_time,
                "lock_build_capacity": store.lock_build_capacity,
            },
        )(),
        outbox=type("Scheduler", (), {"schedule": store.schedule})(),
        resource_request=database_requests,
        catalog=ApprovedResourceCatalog(
            options=(PostgresOption(target_id=deployment_target.id),),
            targets=(target, deployment_target),
        ),
    )
    store.owner_id = user_id

    class AcceptanceAccess:
        async def accept(self, command, source, *, principal):
            return await handler.accept(command, source, actor_id=principal.user_id)

    request_handler = RequestPreviewEnvironmentHandler(
        access=IntegrationStore(),
        github=github,
        acceptance=AcceptanceAccess(),
        principal=AuthenticatedPrincipal(user_id, uuid4()),
    )
    command = RequestPreviewEnvironmentCommand(
        project_id=project_id,
        repository_id=uuid4(),
        environment_definition_id=environment_id,
        pull_request_number=42,
        build_target_id=target.id,
    )
    return handler, command, github, store, database_requests, request_handler


def test_preview_request_resolves_open_pull_request_and_schedules_exact_commit_build():
    handler, command, github, store, _database_requests, request_handler = configured()
    accepted = asyncio.run(request_handler.execute(command))

    instance = store.instances[accepted.environment_id]
    build = store.builds[accepted.build_id]
    assert github.calls == [(GitHubInstallation(installation_id=456), "owner/repo", 42)]
    assert accepted.status is instance.status
    assert accepted.source_commit_sha == "a" * 40
    assert accepted.expires_at == instance.expires_at
    assert instance.source_repository_id == command.repository_id
    assert instance.source_revision.commit_sha == build.source_revision.commit_sha
    assert instance.status is EnvironmentInstanceStatus.REQUESTED
    assert build.status is BuildStatus.QUEUED
    assert store.scheduled == [(build.id, 1, NOW)]


def test_preview_request_atomically_includes_configured_postgres_resource():
    handler, command, _github, store, database_requests, _request_handler = configured()
    command = command.model_copy(update={"database_version": "16"})
    source = ResolvedPreviewSource(
        pull_request_number=42,
        state="open",
        head_commit_sha="a" * 40,
    )

    accepted = asyncio.run(handler.accept(command, source, actor_id=store.owner_id))

    database_command = database_requests.commands[0]
    instance = store.instances[accepted.environment_id]
    assert database_command.project_id == command.project_id
    assert database_command.request.version == "16"
    assert database_command.request.environment_id == command.environment_definition_id
    assert instance.resource_ids == (database_requests.resource_id,)


def test_preview_environment_lifetime_is_capped_by_database_option_lifetime():
    handler, command, _github, store, database_requests, _request_handler = configured()
    command = command.model_copy(update={"database_version": "16"})
    store.project = store.project.set_environment_maximum_lifetime(
        environment_id=command.environment_definition_id,
        maximum_lifetime_seconds=3 * 86_400,
    )
    source = ResolvedPreviewSource(
        pull_request_number=42,
        state="open",
        head_commit_sha="a" * 40,
    )

    accepted = asyncio.run(handler.accept(command, source, actor_id=store.owner_id))

    instance = store.instances[accepted.environment_id]
    resource_command = database_requests.commands[0]
    assert resource_command.request.ttl_seconds == 86_400
    assert instance.expires_at == NOW + timedelta(seconds=resource_command.request.ttl_seconds)
    assert accepted.expires_at == instance.expires_at


def test_preview_request_persists_selected_deployment_configuration_and_database_reference():
    handler, command, _github, store, database_requests, _request_handler = configured()
    command = command.model_copy(
        update={
            "database_version": "16",
            "deployment": PreviewDeploymentInput(
                target_id="runtime-target",
                service_name="service",
                port=8000,
                health_check_path="/health/ready",
                cpu_millis=500,
                memory_bytes=536870912,
                environment=(PreviewDeploymentVariable(name="LOG_LEVEL", public_value="info"),),
            ),
        }
    )
    source = ResolvedPreviewSource(
        pull_request_number=42,
        state="open",
        head_commit_sha="a" * 40,
    )

    accepted = asyncio.run(handler.accept(command, source, actor_id=store.owner_id))

    specification = store.instances[accepted.environment_id].deployment_specification
    assert specification is not None
    assert specification.target_id == "runtime-target"
    assert specification.dockerfile == command.dockerfile_path
    assert specification.build_context == command.build_context
    assert specification.dependencies[0].kind == "postgres"
    assert specification.dependencies[0].version == "16"
    assert specification.environment[0].name == "LOG_LEVEL"
    assert specification.environment[1].name == "DATABASE_URL"
    assert specification.environment[1].secret_reference.id == database_requests.resource_id


def test_preview_rejects_database_and_deployment_on_different_targets_before_requesting_resources():
    handler, command, _github, store, database_requests, _request_handler = configured()
    command = command.model_copy(
        update={
            "database_version": "16",
            "deployment": PreviewDeploymentInput(
                target_id="different-target",
                service_name="service",
                port=8000,
                health_check_path="/health/ready",
                cpu_millis=500,
                memory_bytes=536870912,
            ),
        }
    )
    source = ResolvedPreviewSource(
        pull_request_number=42,
        state="open",
        head_commit_sha="a" * 40,
    )

    with pytest.raises(HubApplicationError, match="same infrastructure target"):
        asyncio.run(handler.accept(command, source, actor_id=store.owner_id))

    assert database_requests.commands == []
    assert store.instances == {}
    assert store.builds == {}


def test_repeated_preview_for_same_source_replays_without_duplicate_build():
    handler, command, _github, store, _database_requests, _request_handler = configured()
    source = ResolvedPreviewSource(
        pull_request_number=42,
        state="open",
        head_commit_sha="a" * 40,
    )
    first = asyncio.run(handler.accept(command, source, actor_id=store.owner_id))
    second = asyncio.run(handler.accept(command, source, actor_id=store.owner_id))

    assert second == first
    assert len(store.instances) == 1
    assert len(store.builds) == 1
    assert len(store.scheduled) == 1


def test_preview_reuses_legacy_client_identified_environment_for_same_source():
    handler, command, _github, store, _database_requests, _request_handler = configured()
    source = ResolvedPreviewSource(
        pull_request_number=42,
        state="open",
        head_commit_sha="a" * 40,
    )
    original = asyncio.run(handler.accept(command, source, actor_id=store.owner_id))
    instance = store.instances.pop(original.environment_id)
    build = store.builds.pop(original.build_id)
    legacy_environment_id, legacy_build_id = uuid4(), uuid4()
    store.instances[legacy_environment_id] = replace(
        instance, id=legacy_environment_id, build_id=legacy_build_id
    )
    store.builds[legacy_build_id] = replace(build, id=legacy_build_id)

    replay = asyncio.run(handler.accept(command, source, actor_id=store.owner_id))

    assert replay.environment_id == legacy_environment_id
    assert replay.build_id == legacy_build_id
    assert len(store.instances) == 1
    assert len(store.builds) == 1
    assert len(store.scheduled) == 1


def test_closed_pull_request_is_rejected_without_persisting_state():
    handler, command, _github, store, _database_requests, request_handler = configured(
        state="closed"
    )

    with pytest.raises(HubApplicationError, match="Only an open pull request"):
        asyncio.run(request_handler.execute(command))

    assert store.instances == {}
    assert store.builds == {}
    assert store.scheduled == []


def test_changed_pull_request_head_creates_a_new_immutable_preview():
    handler, command, _github, store, _database_requests, _request_handler = configured()
    source = ResolvedPreviewSource(
        pull_request_number=42,
        state="open",
        head_commit_sha="a" * 40,
    )
    first = asyncio.run(handler.accept(command, source, actor_id=store.owner_id))
    changed_source = source.model_copy(update={"head_commit_sha": "b" * 40})

    changed = asyncio.run(handler.accept(command, changed_source, actor_id=store.owner_id))

    assert changed.environment_id != first.environment_id
    assert changed.build_id != first.build_id
    assert changed.source_commit_sha == "b" * 40
    assert len(store.instances) == 2
    assert len(store.builds) == 2


def test_closed_pull_request_replays_an_already_accepted_source_revision():
    handler, command, _github, store, _database_requests, _request_handler = configured()
    open_source = ResolvedPreviewSource(
        pull_request_number=42,
        state="open",
        head_commit_sha="a" * 40,
    )
    accepted = asyncio.run(handler.accept(command, open_source, actor_id=store.owner_id))
    closed_source = open_source.model_copy(update={"state": "closed"})

    replay = asyncio.run(handler.accept(command, closed_source, actor_id=store.owner_id))

    assert replay == accepted
    assert len(store.instances) == 1
    assert len(store.builds) == 1
    assert len(store.scheduled) == 1


def test_same_preview_identity_cannot_be_reused_with_different_database_dependency():
    handler, command, _github, store, database_requests, _request_handler = configured()
    first_command = command.model_copy(update={"database_version": "16"})
    source = ResolvedPreviewSource(
        pull_request_number=42,
        state="open",
        head_commit_sha="a" * 40,
    )
    asyncio.run(handler.accept(first_command, source, actor_id=store.owner_id))

    with pytest.raises(HubApplicationError, match="different deployment inputs"):
        asyncio.run(
            handler.accept(
                command.model_copy(update={"database_version": "15"}),
                source,
                actor_id=store.owner_id,
            )
        )

    assert len(store.instances) == 1
    assert len(store.builds) == 1
    assert len(database_requests.commands) == 1
