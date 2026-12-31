"""GitHub provider correlation for customer-owned deployments."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from hub.application.interfaces.delivery import (
    GitHubDeployment,
    GitHubExternalDeploymentReference,
    GitHubWorkflow,
    GitHubWorkflowRun,
)
from hub.domain.delivery.application_deployment import ApplicationDeployment
from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from ownlayer_contracts.delivery import CustomerWorkflowDeploymentContext
from tests.unit.image_build_fixtures import worker_succeeded_build
from worker.jobs.source_control.contracts import (
    GitHubDeploymentEnvironment,
    GitHubDeploymentExecutionContext,
    GitHubInstallation,
)
from worker.providers.github.actions_deployment import GitHubActionsDeploymentProvider

NOW = datetime(2026, 12, 14, tzinfo=UTC)
IMAGE_DIGEST = "sha256:" + "e" * 64
CONFIGURATION_SHA = "c" * 40


def customer_deployment() -> tuple[ApplicationDeployment, Environment]:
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
    build = ImageBuild.accept_customer_workflow(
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
    completed = worker_succeeded_build(build, digest=IMAGE_DIGEST)
    environment = Environment(
        id=uuid4(),
        project_id=project_id,
        name=EnvironmentName("production"),
        maximum_lifetime_seconds=None,
        lifetime=EnvironmentLifetime.PERSISTENT,
    ).assign_customer_server(server_id=uuid4(), domain=EnvironmentDomain("api.example.com"))
    deployment = ApplicationDeployment.request_customer_workflow(
        deployment_id=uuid4(),
        environment=environment,
        build=completed,
        now=NOW + timedelta(seconds=4),
    )
    return deployment, environment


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
    class Access:
        async def deployment(self, *, project_id, repository_id, environment_id):
            environment = project.environments[0]
            return GitHubDeploymentExecutionContext(
                slug="example/api",
                default_branch="main",
                installation_id=456,
                environment=GitHubDeploymentEnvironment(
                    id=environment.id,
                    name="production",
                    domain=environment.domain.value,
                ),
                configuration_commit_sha=CONFIGURATION_SHA,
            )

    return GitHubActionsDeploymentProvider(Access(), github, github)


def project_for(environment: Environment):
    return SimpleNamespace(id=environment.project_id, environments=(environment,))


def execution_context(deployment: ApplicationDeployment) -> CustomerWorkflowDeploymentContext:
    assert deployment.project_environment_id is not None
    return CustomerWorkflowDeploymentContext(
        deployment_id=deployment.id,
        project_id=deployment.project_id,
        repository_id=deployment.repository_id,
        build_id=deployment.build_id,
        project_environment_id=deployment.project_environment_id,
        generation=deployment.generation,
        version=deployment.version,
        attempt=deployment.attempts,
        status="deploying",
        source_commit_sha=deployment.artifact.source_revision.commit_sha,
        configuration_digest=deployment.artifact.configuration_digest,
        image_digest=deployment.artifact.digest,
        service_name=deployment.specification.service_name,
        external_workflow_run_id=None,
    )


def test_dispatch_pins_persistent_deployment_to_immutable_artifact_and_environment(monkeypatch):
    deployment, environment = customer_deployment()
    github = GitHubFake()
    provider = make_provider(monkeypatch, github, project_for(environment))

    context = execution_context(deployment)
    asyncio.run(provider.dispatch(context))

    credential, slug, workflow_id, branch, inputs = github.dispatched[0]
    assert credential == GitHubInstallation(installation_id=456)
    assert (slug, workflow_id, branch) == ("example/api", "456", "main")
    assert inputs == {
        "operation_id": str(context.deployment_id),
        "deployment_id": str(context.deployment_id),
        "build_id": str(deployment.build_id),
        "source_commit_sha": context.source_commit_sha,
        "configuration_commit_sha": CONFIGURATION_SHA,
        "configuration_digest": context.configuration_digest,
        "environment": "production",
        "image_digest": context.image_digest,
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

    result = asyncio.run(provider.observe(execution_context(deployment)))

    assert result.status == "succeeded"
    assert result.run_id == "98765"
    assert result.endpoint is not None
    assert result.endpoint.url == "https://api.example.com"
