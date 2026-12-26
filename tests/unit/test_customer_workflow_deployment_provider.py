"""GitHub provider correlation for customer-owned deployments."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from hub.application.interfaces.delivery import (
    GitHubDeployment,
    GitHubExternalDeploymentReference,
    GitHubWorkflow,
    GitHubWorkflowRun,
)
from hub.application.interfaces.source_control import GitHubInstallation
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.build import Build
from hub.domain.delivery.deployment import Deployment
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.infra.delivery.github_actions_deployment import GitHubActionsDeploymentProvider

NOW = datetime(2026, 12, 14, tzinfo=UTC)
IMAGE_DIGEST = "sha256:" + "e" * 64
CONFIGURATION_SHA = "c" * 40


def customer_deployment() -> tuple[Deployment, Environment]:
    project_id, repository_id, service_id = uuid4(), uuid4(), uuid4()
    configuration = DeploymentSpecification(
        service_name="api",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health/ready"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=1024**3),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id="customer-vps",
    )
    build = Build.accept_customer_workflow(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=repository_id,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
        dockerfile_path="Dockerfile",
        build_context=".",
        service_id=service_id,
        service_configuration_revision=1,
        service_configuration=configuration,
    )
    started = build.start_external(generation=1, now=NOW + timedelta(seconds=1))
    external = started.record_external_workflow_run(run_id="9001")
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=build.id,
        project_id=project_id,
        repository_id=repository_id,
        source_revision=build.source_revision,
        configuration_digest=build.configuration_digest,
        architecture=build.architecture,
        registry="ghcr.io",
        image_repository="customer/api",
        digest=IMAGE_DIGEST,
        created_at=NOW + timedelta(seconds=2),
    )
    completed = external.succeed_external(artifact=artifact, now=NOW + timedelta(seconds=3))
    environment = Environment(
        id=uuid4(),
        project_id=project_id,
        name=EnvironmentName("production"),
        maximum_lifetime_seconds=None,
        lifetime=EnvironmentLifetime.PERSISTENT,
    ).assign_customer_server(server_id=uuid4(), domain=EnvironmentDomain("api.example.com"))
    deployment = Deployment.request_customer_workflow(
        deployment_id=uuid4(),
        environment=environment,
        build=completed,
        now=NOW + timedelta(seconds=4),
    )
    return deployment, environment


class SourceControlStateFake:
    def __init__(self) -> None:
        self.project_id = None
        self.connector_id = uuid4()

    async def get_repository_state(self, *, project_id, repository_id):
        self.project_id = project_id
        return ConnectedRepository(
            id=repository_id,
            project_id=project_id,
            connection_id=self.connector_id,
            provider=SourceControlProvider.GITHUB,
            provider_repository_id="123456",
            slug=RepositorySlug("example/api"),
            web_url="https://github.com/example/api",
            default_branch="main",
        )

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

    async def list_workflows(self, _credential, _repository):
        return (
            GitHubWorkflow(
                id="456",
                name="Developers-Hub deploy",
                path=".github/workflows/developers-hub-deploy.yml",
                state="active",
                html_url="https://github.com/example/api/actions/workflows/deploy.yml",
            ),
        )

    async def trigger_workflow(self, *args):
        self.dispatched.append(args)
        return "9002"

    async def list_workflow_runs(self, _credential, _repository, _workflow_id):
        return self.runs

    async def list_deployments(self, _credential, _repository):
        return self.deployments


def make_provider(monkeypatch, github: GitHubFake, project) -> GitHubActionsDeploymentProvider:
    integrations = SourceControlStateFake()
    monkeypatch.setattr(
        "hub.infra.delivery.github_actions_deployment.SQLAlchemySourceControlQueries",
        lambda _session: integrations,
    )
    monkeypatch.setattr(
        "hub.infra.delivery.github_actions_deployment.SQLAlchemyConnectedRepositoryRepository",
        lambda _session: integrations,
    )
    monkeypatch.setattr(
        "hub.infra.delivery.github_actions_deployment.SQLAlchemyProjectRepository",
        lambda _session: SimpleNamespace(get=lambda _project_id: _get(project)),
    )
    monkeypatch.setattr(
        "hub.infra.delivery.github_actions_deployment.SQLAlchemyProjectOnboardingRepository",
        lambda _session: SimpleNamespace(
            get=lambda **_: _get(
                SimpleNamespace(
                    stage=ProjectOnboardingStage.DELIVERY_CONFIGURED,
                    configuration_head_commit_sha=CONFIGURATION_SHA,
                )
            )
        ),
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

    return GitHubActionsDeploymentProvider(Sessions(), github)


async def _get(project):
    return project


def project_for(environment: Environment):
    return SimpleNamespace(id=environment.project_id, environments=(environment,))


def test_dispatch_pins_persistent_deployment_to_immutable_artifact_and_environment(monkeypatch):
    deployment, environment = customer_deployment()
    github = GitHubFake()
    provider = make_provider(monkeypatch, github, project_for(environment))

    asyncio.run(provider.dispatch(deployment))

    credential, slug, workflow_id, branch, inputs = github.dispatched[0]
    assert credential == GitHubInstallation(installation_id=456)
    assert (slug, workflow_id, branch) == ("example/api", "456", "main")
    assert inputs == {
        "operation_id": str(deployment.id),
        "deployment_id": str(deployment.id),
        "build_id": str(deployment.build_id),
        "source_commit_sha": deployment.artifact.source_revision.commit_sha,
        "configuration_commit_sha": CONFIGURATION_SHA,
        "configuration_digest": deployment.artifact.configuration_digest,
        "environment": "production",
        "image_digest": IMAGE_DIGEST,
        "environment_id": str(environment.id),
    }


def test_observation_requires_correlated_run_and_successful_health_deployment(monkeypatch):
    deployment, environment = customer_deployment()
    github = GitHubFake()
    github.runs = (
        GitHubWorkflowRun(
            id="98765",
            workflow_id="456",
            workflow_name="Developers-Hub deploy",
            display_title=f"Developers-Hub deploy {deployment.id} {deployment.id}",
            operation_id=deployment.id,
            deployment_id=deployment.id,
            status="completed",
            conclusion="success",
            event="workflow_dispatch",
            branch="main",
            commit_sha=deployment.artifact.source_revision.commit_sha,
            web_url="https://github.com/example/api/actions/runs/98765",
            created_at=NOW,
            updated_at=NOW,
        ),
    )
    github.deployments = (
        GitHubDeployment(
            id="123",
            environment="developers-hub-deployment",
            state="success",
            ref=deployment.artifact.source_revision.commit_sha,
            commit_sha=deployment.artifact.source_revision.commit_sha,
            web_url="https://api.example.com",
            created_at=NOW,
            updated_at=NOW,
            customer_deployment=GitHubExternalDeploymentReference(
                operation_id=deployment.id,
                deployment_id=deployment.id,
                build_id=deployment.build_id,
                workflow_run_id="98765",
                environment_id=environment.id,
                image_digest=IMAGE_DIGEST,
                endpoint_url="https://api.example.com",
                source_commit_sha=deployment.artifact.source_revision.commit_sha,
                configuration_digest=deployment.artifact.configuration_digest,
                configuration_commit_sha=CONFIGURATION_SHA,
            ),
        ),
    )
    provider = make_provider(monkeypatch, github, project_for(environment))

    result = asyncio.run(provider.observe(deployment))

    assert result.status == "succeeded"
    assert result.run_id == "98765"
    assert result.endpoint is not None
    assert result.endpoint.url == "https://api.example.com"
