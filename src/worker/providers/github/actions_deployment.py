"""Customer-owned GitHub Actions dispatch and reconciliation for deployments."""

from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)
from hub.domain.delivery.deployment import (
    ApplicationEndpoint,
    Deployment,
    DeploymentExecutionStrategy,
)
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.projects.environment import Environment, EnvironmentLifetime
from hub.domain.source_control.connection import SourceControlProvider
from hub.infra.persistence.onboarding.repository import SQLAlchemyProjectOnboardingRepository
from hub.infra.persistence.projects.repository import SQLAlchemyProjectRepository
from hub.infra.persistence.source_control.connections import (
    SQLAlchemySourceControlQueries,
)
from hub.infra.persistence.source_control.repositories import (
    SQLAlchemyConnectedRepositoryStore,
)
from worker.jobs.deployments.contracts import (
    CustomerWorkflowDeploymentProvider,
    ExternalDeploymentObservation,
    ExternalDeploymentProviderFailure,
)
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubDeploymentProvider, GitHubWorkflowProvider

_WORKFLOW_PATH = ".github/workflows/developers-hub-deploy.yml"
_RUN_VISIBILITY_TIMEOUT = timedelta(minutes=10)
_NON_RETRYABLE_ACCESS_ERRORS = {
    "repository_not_found",
    "repository_disconnected",
    "connector_not_found",
    "connector_disconnected",
    "connector_credential_invalid",
}


class GitHubActionsDeploymentProvider(CustomerWorkflowDeploymentProvider):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        github: GitHubWorkflowProvider,
        deployments: GitHubDeploymentProvider,
    ) -> None:
        self._sessions = sessions
        self._github = github
        self._deployments = deployments

    async def dispatch(self, deployment: Deployment) -> str | None:
        self._require_customer_deployment(deployment)
        (
            slug,
            branch,
            credential,
            environment,
            configuration_commit_sha,
        ) = await self._provider_access(deployment)
        assert environment.domain is not None
        workflow_id = await self._workflow_id(credential, slug)
        try:
            return await self._github.trigger_workflow(
                credential,
                slug,
                workflow_id,
                branch,
                {
                    "operation_id": str(deployment.id),
                    "deployment_id": str(deployment.id),
                    "build_id": str(deployment.build_id),
                    "source_commit_sha": deployment.artifact.source_revision.commit_sha,
                    "configuration_commit_sha": configuration_commit_sha,
                    "configuration_digest": deployment.artifact.configuration_digest,
                    "environment": environment.name.value,
                    "image_digest": deployment.artifact.digest,
                    "environment_id": str(environment.id),
                },
            )
        except HubApplicationError as error:
            raise ExternalDeploymentProviderFailure(
                "customer_deployment_dispatch_failed",
                retryable=error.kind in {"unavailable", "upstream_failure"},
                side_effect_may_have_started=True,
            ) from error

    async def observe(self, deployment: Deployment) -> ExternalDeploymentObservation:
        self._require_customer_deployment(deployment)
        slug, _, credential, environment, configuration_commit_sha = await self._provider_access(
            deployment
        )
        assert environment.domain is not None
        workflow_id = await self._workflow_id(credential, slug)
        try:
            runs = await self._github.list_workflow_runs(credential, slug, workflow_id)
            matching_runs = tuple(
                run
                for run in runs
                if run.workflow_id == workflow_id
                and run.event == "workflow_dispatch"
                and run.operation_id == deployment.id
                and run.deployment_id == deployment.id
                and (
                    deployment.external_workflow_run_id is None
                    or run.id == deployment.external_workflow_run_id
                )
            )
            if not matching_runs:
                return ExternalDeploymentObservation.from_provider(
                    run_id=None,
                    status="not_found",
                    endpoint=None,
                    observed_at=datetime.now(UTC),
                )
            run = max(matching_runs, key=lambda item: (item.created_at, int(item.id)))
            if run.status != "completed":
                status = cast(
                    Literal["queued", "in_progress", "awaiting_result"],
                    run.status if run.status in {"queued", "in_progress"} else "awaiting_result",
                )
                return ExternalDeploymentObservation.from_provider(
                    run_id=run.id,
                    status=status,
                    endpoint=None,
                    observed_at=datetime.now(UTC),
                )
            if run.conclusion != "success":
                return ExternalDeploymentObservation.from_provider(
                    run_id=run.id,
                    status="failed",
                    endpoint=None,
                    observed_at=datetime.now(UTC),
                )

            deployments = await self._deployments.list_deployments(credential, slug)
            outcome = next(
                (
                    record
                    for record in sorted(
                        deployments,
                        key=lambda item: (item.created_at, int(item.id)),
                        reverse=True,
                    )
                    if record.environment == "developers-hub-deployment"
                    and record.state in {"success", "failure"}
                    and record.commit_sha == deployment.artifact.source_revision.commit_sha
                    and record.customer_deployment is not None
                    and record.customer_deployment.operation_id == deployment.id
                    and record.customer_deployment.deployment_id == deployment.id
                    and record.customer_deployment.build_id == deployment.build_id
                    and record.customer_deployment.workflow_run_id == run.id
                    and record.customer_deployment.environment_id == environment.id
                    and record.customer_deployment.endpoint_url
                    == f"https://{environment.domain.value}"
                    and record.customer_deployment.source_commit_sha
                    == deployment.artifact.source_revision.commit_sha
                    and record.customer_deployment.configuration_digest
                    == deployment.artifact.configuration_digest
                    and record.customer_deployment.configuration_commit_sha
                    == configuration_commit_sha
                ),
                None,
            )
            if outcome is None:
                return ExternalDeploymentObservation.from_provider(
                    run_id=run.id,
                    status="awaiting_result",
                    endpoint=None,
                    observed_at=datetime.now(UTC),
                )
            observed_at = datetime.now(UTC)
            if outcome.state != "success":
                return ExternalDeploymentObservation.from_provider(
                    run_id=run.id,
                    status="failed",
                    endpoint=None,
                    observed_at=observed_at,
                )
            reference = outcome.customer_deployment
            if reference is None or reference.image_digest != deployment.artifact.digest:
                raise ExternalDeploymentProviderFailure(
                    "customer_deployment_artifact_mismatch", retryable=False
                )
            return ExternalDeploymentObservation.from_provider(
                run_id=run.id,
                status="succeeded",
                endpoint=ApplicationEndpoint(
                    url=f"https://{environment.domain.value}",
                    routing_reference=f"customer:{deployment.id}",
                ),
                observed_at=observed_at,
            )
        except HubApplicationError as error:
            raise ExternalDeploymentProviderFailure(
                "customer_deployment_observation_failed",
                retryable=error.kind in {"unavailable", "upstream_failure"},
            ) from error

    async def _provider_access(
        self, deployment: Deployment
    ) -> tuple[str, str, GitHubInstallation, Environment, str]:
        try:
            async with self._sessions() as session, session.begin():
                projects = SQLAlchemyProjectRepository(session)
                project = await projects.get(deployment.project_id)
                if project is None:
                    raise ExternalDeploymentProviderFailure("project_not_found", retryable=False)
                environment = next(
                    (
                        item
                        for item in project.environments
                        if item.id == deployment.project_environment_id
                    ),
                    None,
                )
                if (
                    environment is None
                    or environment.lifetime is not EnvironmentLifetime.PERSISTENT
                    or environment.customer_server_id is None
                    or environment.domain is None
                ):
                    raise ExternalDeploymentProviderFailure(
                        "deployment_environment_changed", retryable=False
                    )
                onboardings = SQLAlchemyProjectOnboardingRepository(session)
                onboarding = await onboardings.get(project_id=deployment.project_id)
                if (
                    onboarding is None
                    or onboarding.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURED
                    or onboarding.configuration_head_commit_sha is None
                ):
                    raise ExternalDeploymentProviderFailure(
                        "customer_delivery_not_configured", retryable=False
                    )
                if environment.name.value not in {"development", "production"}:
                    raise ExternalDeploymentProviderFailure(
                        "unsupported_deployment_environment", retryable=False
                    )
                integrations = SQLAlchemyConnectedRepositoryStore(session)
                source_control_queries = SQLAlchemySourceControlQueries(session)
                repository = await integrations.get_repository_state(
                    project_id=deployment.project_id,
                    repository_id=deployment.repository_id,
                )
                if repository is None or not repository.connected:
                    raise ExternalDeploymentProviderFailure(
                        "repository_disconnected", retryable=False
                    )
                if repository.provider is not SourceControlProvider.GITHUB:
                    raise ExternalDeploymentProviderFailure(
                        "github_repository_required", retryable=False
                    )
                access = await get_repository_provider_access(
                    source_control_queries,
                    project_id=deployment.project_id,
                    repository_id=deployment.repository_id,
                )
                return (
                    access.slug,
                    repository.default_branch,
                    GitHubInstallation(access.installation.installation_id),
                    environment,
                    onboarding.configuration_head_commit_sha,
                )
        except HubApplicationError as error:
            raise ExternalDeploymentProviderFailure(
                error.code,
                retryable=error.code not in _NON_RETRYABLE_ACCESS_ERRORS,
            ) from error

    async def _workflow_id(self, credential: GitHubInstallation, repository_slug: str) -> str:
        try:
            workflows = await self._github.list_workflows(credential, repository_slug)
        except HubApplicationError as error:
            raise ExternalDeploymentProviderFailure(
                "customer_deployment_workflow_discovery_failed",
                retryable=error.kind in {"unavailable", "upstream_failure"},
            ) from error
        workflow = next(
            (
                item
                for item in workflows
                if item.path.lstrip("/") == _WORKFLOW_PATH and item.state == "active"
            ),
            None,
        )
        if workflow is None:
            raise ExternalDeploymentProviderFailure(
                "customer_deployment_workflow_not_configured", retryable=False
            )
        return workflow.id

    @staticmethod
    def _require_customer_deployment(deployment: Deployment) -> None:
        if (
            deployment.execution_strategy is not DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            or deployment.project_environment_id is None
        ):
            raise ExternalDeploymentProviderFailure(
                "deployment_execution_strategy_mismatch", retryable=False
            )
