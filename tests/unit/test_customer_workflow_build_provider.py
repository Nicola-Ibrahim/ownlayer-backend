"""Customer GitHub Actions build dispatch and authoritative outcome observation."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

from hub.application.interfaces.delivery import (
    GitHubDeployment,
    GitHubDeploymentReference,
    GitHubWorkflow,
    GitHubWorkflowRun,
)
from hub.application.interfaces.source_control import GitHubInstallation
from hub.domain.delivery.build import Build
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.infra.delivery.github_actions_build import GitHubActionsBuildProvider

NOW = datetime(2026, 12, 12, tzinfo=UTC)
IMAGE_DIGEST = "sha256:" + "a" * 64


def customer_build() -> Build:
    specification = DeploymentSpecification(
        service_name="api",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=1024**3),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id="github-actions",
    )
    return Build.accept_customer_workflow(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
        dockerfile_path="Dockerfile",
        build_context=".",
        service_id=uuid4(),
        service_configuration_revision=1,
        service_configuration=specification,
    )


class SourceControlStateFake:
    def __init__(self, _session) -> None:
        self.connector_id = uuid4()
        self.repository: ConnectedRepository | None = None
        self.project_id = None

    async def get_repository_state(self, *, project_id, repository_id):
        self.project_id = project_id
        self.repository = ConnectedRepository(
            id=repository_id,
            project_id=project_id,
            connection_id=self.connector_id,
            provider=SourceControlProvider.GITHUB,
            provider_repository_id="123456",
            slug=RepositorySlug("example/api"),
            web_url="https://github.com/example/api",
            default_branch="main",
        )
        return self.repository

    async def get_repository_provider_context(self, *, project_id, repository_id):
        from hub.application.interfaces.source_control import RepositoryProviderContext

        return RepositoryProviderContext(
            repository_slug="example/api",
            repository_connected=True,
            connector_connected=True,
            installation_id=456,
        )

    async def get_source_control_connection(self, *, project_id, connector_id):
        assert project_id == self.project_id
        return SourceControlConnection(
            connector_id,
            project_id,
            SourceControlProvider.GITHUB,
            "example",
            uuid4(),
            installation_id=456,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
        )

    async def get_installation(self, *, project_id, connector_id):
        assert project_id == self.project_id
        assert connector_id == self.connector_id
        return GitHubInstallation(installation_id=456)


class GitHubFake:
    def __init__(self) -> None:
        self.dispatched = []
        self.runs: tuple[GitHubWorkflowRun, ...] = ()
        self.deployments: tuple[GitHubDeployment, ...] = ()
        self.cancelled: list[str] = []

    async def list_workflows(self, _credential, _repository):
        return (
            GitHubWorkflow(
                id="456",
                name="Developers-Hub build",
                path=".github/workflows/developers-hub-build.yml",
                state="active",
                html_url="https://github.com/example/api/actions/workflows/build.yml",
            ),
        )

    async def trigger_workflow(self, *args):
        self.dispatched.append(args)
        return "98765"

    async def list_workflow_runs(self, _credential, _repository, _workflow_id):
        return self.runs

    async def get_workflow_run(self, _credential, _repository, run_id):
        return next(run for run in self.runs if run.id == run_id)

    async def cancel_workflow(self, _credential, _repository, run_id):
        self.cancelled.append(run_id)

    async def list_deployments(self, _credential, _repository):
        return self.deployments


def make_provider(monkeypatch, github: GitHubFake):
    repository = SourceControlStateFake(None)

    def repository_factory(_session):
        return repository

    monkeypatch.setattr(
        "hub.infra.delivery.github_actions_build.SQLAlchemySourceControlQueries",
        repository_factory,
    )
    monkeypatch.setattr(
        "hub.infra.delivery.github_actions_build.SQLAlchemyConnectedRepositoryRepository",
        repository_factory,
    )

    @asynccontextmanager
    async def session_context():
        class Session:
            def begin(self):
                return session_context()

        yield Session()

    class Sessions:
        def __call__(self):
            return session_context()

    return GitHubActionsBuildProvider(Sessions(), github), repository


def test_dispatch_targets_generated_workflow_and_pins_accepted_inputs(monkeypatch):
    build = customer_build()
    github = GitHubFake()
    provider, repository = make_provider(monkeypatch, github)

    asyncio.run(provider.dispatch(build))

    assert repository.repository is not None
    assert len(github.dispatched) == 1
    credential, slug, workflow_id, branch, inputs = github.dispatched[0]
    assert credential == GitHubInstallation(installation_id=456)
    assert (slug, workflow_id, branch) == ("example/api", "456", "main")
    assert inputs == {
        "operation_id": str(build.id),
        "build_id": str(build.id),
        "source_commit_sha": build.source_revision.commit_sha,
        "configuration_digest": build.configuration_digest,
        "architecture": build.architecture,
    }


def test_observation_requires_completed_correlated_run_and_successful_digest(monkeypatch):
    build = customer_build()
    github = GitHubFake()
    github.runs = (
        GitHubWorkflowRun(
            id="98765",
            workflow_id="456",
            workflow_name="Developers-Hub build",
            display_title=f"Developers-Hub build {build.id} {build.id}",
            operation_id=build.id,
            build_id=build.id,
            status="completed",
            conclusion="success",
            event="workflow_dispatch",
            branch="main",
            commit_sha="c" * 40,
            web_url="https://github.com/example/api/actions/runs/98765",
            created_at=NOW,
            updated_at=NOW,
        ),
    )
    github.deployments = (
        GitHubDeployment(
            id="123",
            environment="developers-hub-build",
            state="success",
            ref=build.source_revision.commit_sha,
            commit_sha=build.source_revision.commit_sha,
            web_url="https://github.com/example/api/actions/runs/98765",
            created_at=NOW,
            updated_at=NOW,
            developers_hub=GitHubDeploymentReference(
                operation_id=build.id,
                build_id=build.id,
                workflow_run_id="98765",
                source_commit_sha=build.source_revision.commit_sha,
                configuration_digest=build.configuration_digest,
                image_digest=IMAGE_DIGEST,
            ),
        ),
    )
    provider, _ = make_provider(monkeypatch, github)

    result = asyncio.run(provider.observe(build))

    assert result.status == "succeeded"
    assert result.run_id == "98765"
    assert result.image_digest == IMAGE_DIGEST


def test_observation_rejects_a_run_with_another_operation_identity(monkeypatch):
    build = customer_build()
    github = GitHubFake()
    github.runs = (
        GitHubWorkflowRun(
            id="98765",
            workflow_id="456",
            workflow_name="Developers-Hub build",
            display_title=f"Developers-Hub build {build.id} {build.id}",
            operation_id=build.id,
            build_id=uuid4(),
            status="completed",
            conclusion="success",
            event="workflow_dispatch",
            branch="main",
            commit_sha="c" * 40,
            web_url="https://github.com/example/api/actions/runs/98765",
            created_at=NOW,
            updated_at=NOW,
        ),
    )
    provider, _ = make_provider(monkeypatch, github)

    result = asyncio.run(provider.observe(build))

    assert result.status == "not_found"
    assert result.run_id is None


def test_cancel_targets_only_the_persisted_external_workflow_run(monkeypatch):
    started = customer_build().start_external(generation=1, now=NOW)
    started = started.record_external_workflow_run(run_id="98765")
    cancelled = started.cancel(generation=1, now=NOW)
    github = GitHubFake()
    github.runs = (
        GitHubWorkflowRun(
            id="98765",
            workflow_id="456",
            workflow_name="Developers-Hub build",
            operation_id=cancelled.id,
            build_id=cancelled.id,
            status="in_progress",
            conclusion=None,
            event="workflow_dispatch",
            branch="main",
            commit_sha="c" * 40,
            web_url="https://github.com/example/api/actions/runs/98765",
            created_at=NOW,
            updated_at=NOW,
        ),
    )
    provider, _ = make_provider(monkeypatch, github)

    complete = asyncio.run(provider.cancel(cancelled))

    assert complete is False
    assert github.cancelled == ["98765"]
