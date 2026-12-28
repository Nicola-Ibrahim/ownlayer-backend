"""Customer-owned GitHub Actions adapter for durable application builds."""

from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)
from hub.domain.delivery.build import Build, BuildExecutionStrategy
from hub.infra.persistence.source_control.connections import (
    SQLAlchemySourceControlQueries,
)
from hub.infra.persistence.source_control.repositories import (
    SQLAlchemyConnectedRepositoryStore,
)
from worker.jobs.builds.contracts import (
    CustomerWorkflowBuildProvider,
    ExternalBuildObservation,
    ExternalBuildProviderFailure,
)
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import (
    GitHubDeploymentProvider,
    GitHubWorkflowProvider,
    GitHubWorkflowRun,
)

_WORKFLOW_PATH = ".github/workflows/developers-hub-build.yml"
_RUN_VISIBILITY_TIMEOUT = timedelta(minutes=10)
_NON_RETRYABLE_ACCESS_ERRORS = {
    "repository_not_found",
    "repository_disconnected",
    "connector_not_found",
    "connector_disconnected",
    "connector_credential_invalid",
}


class GitHubActionsBuildProvider(CustomerWorkflowBuildProvider):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        github: GitHubWorkflowProvider,
        deployments: GitHubDeploymentProvider,
    ) -> None:
        self._sessions = sessions
        self._github = github
        self._deployments = deployments

    async def dispatch(self, build: Build) -> str | None:
        self._require_customer_build(build)
        slug, default_branch, credential = await self._provider_access(build)
        workflow_id = await self._workflow_id(credential, slug)
        try:
            return await self._github.trigger_workflow(
                credential,
                slug,
                workflow_id,
                default_branch,
                {
                    "operation_id": str(build.id),
                    "build_id": str(build.id),
                    "source_commit_sha": build.source_revision.commit_sha,
                    "configuration_digest": build.configuration_digest,
                    "architecture": build.architecture,
                },
            )
        except HubApplicationError as error:
            raise ExternalBuildProviderFailure(
                "customer_workflow_dispatch_failed",
                retryable=error.kind in {"unavailable", "upstream_failure"},
                side_effect_may_have_started=True,
            ) from error

    async def observe(self, build: Build) -> ExternalBuildObservation:
        self._require_customer_build(build)
        slug, _, credential = await self._provider_access(build)
        workflow_id = await self._workflow_id(credential, slug)
        try:
            runs = await self._github.list_workflow_runs(credential, slug, workflow_id)
            matching_runs = tuple(
                run
                for run in runs
                if run.workflow_id == workflow_id
                and run.event == "workflow_dispatch"
                and run.operation_id == build.id
                and run.build_id == build.id
                and (
                    build.external_workflow_run_id is None
                    or run.id == build.external_workflow_run_id
                )
            )
            if not matching_runs:
                return ExternalBuildObservation.from_provider(
                    run_id=None,
                    status="not_found",
                    image_digest=None,
                    observed_at=datetime.now(UTC),
                )
            run = max(matching_runs, key=lambda item: (item.created_at, int(item.id)))
            if run.status != "completed":
                status = cast(
                    Literal["queued", "in_progress", "awaiting_result"],
                    run.status if run.status in {"queued", "in_progress"} else "awaiting_result",
                )
                return ExternalBuildObservation.from_provider(
                    run_id=run.id,
                    status=status,
                    image_digest=None,
                    observed_at=datetime.now(UTC),
                )
            if run.conclusion != "success":
                return ExternalBuildObservation.from_provider(
                    run_id=run.id,
                    status="failed",
                    image_digest=None,
                    observed_at=datetime.now(UTC),
                )

            deployments = await self._deployments.list_deployments(credential, slug)
            outcome = next(
                (
                    deployment
                    for deployment in sorted(
                        deployments,
                        key=lambda item: (item.created_at, int(item.id)),
                        reverse=True,
                    )
                    if deployment.environment == "developers-hub-build"
                    and deployment.state == "success"
                    and deployment.commit_sha == build.source_revision.commit_sha
                    and deployment.developers_hub is not None
                    and deployment.developers_hub.operation_id == build.id
                    and deployment.developers_hub.build_id == build.id
                    and deployment.developers_hub.workflow_run_id == run.id
                    and deployment.developers_hub.source_commit_sha
                    == build.source_revision.commit_sha
                    and deployment.developers_hub.configuration_digest == build.configuration_digest
                ),
                None,
            )
            reference = None if outcome is None else outcome.developers_hub
            image_digest = None if reference is None else reference.image_digest
            if image_digest is None:
                return ExternalBuildObservation.from_provider(
                    run_id=run.id,
                    status="awaiting_result",
                    image_digest=None,
                    observed_at=datetime.now(UTC),
                )
            if build.service_configuration is None:
                raise ExternalBuildProviderFailure(
                    "build_service_configuration_missing",
                    retryable=False,
                )
            return ExternalBuildObservation.from_provider(
                run_id=run.id,
                status="succeeded",
                image_digest=image_digest,
                observed_at=datetime.now(UTC),
                image_repository=(
                    f"{slug.split('/', maxsplit=1)[0].casefold()}/"
                    f"{build.service_configuration.service_name}"
                ),
            )
        except HubApplicationError as error:
            raise ExternalBuildProviderFailure(
                "customer_workflow_observation_failed",
                retryable=error.kind in {"unavailable", "upstream_failure"},
            ) from error

    async def cancel(self, build: Build) -> bool:
        self._require_customer_build(build)
        slug, _, credential = await self._provider_access(build)
        workflow_id = await self._workflow_id(credential, slug)
        try:
            if build.external_workflow_run_id is not None:
                try:
                    run = await self._github.get_workflow_run(
                        credential, slug, build.external_workflow_run_id
                    )
                except HubApplicationError as error:
                    if error.kind == "not_found":
                        return True
                    raise
                runs: tuple[GitHubWorkflowRun, ...] = (run,)
            else:
                runs = await self._github.list_workflow_runs(credential, slug, workflow_id)
            matching_runs = tuple(
                run
                for run in runs
                if run.workflow_id == workflow_id
                and run.event == "workflow_dispatch"
                and run.operation_id == build.id
                and run.build_id == build.id
            )
            if not matching_runs:
                return (
                    build.started_at is not None
                    and build.completed_at is not None
                    and build.completed_at - build.started_at >= _RUN_VISIBILITY_TIMEOUT
                )
            run = max(matching_runs, key=lambda item: (item.created_at, int(item.id)))
            if run.status == "completed":
                return True
            await self._github.cancel_workflow(credential, slug, run.id)
            return False
        except HubApplicationError as error:
            raise ExternalBuildProviderFailure(
                "customer_workflow_cancellation_failed",
                retryable=error.kind in {"unavailable", "upstream_failure", "not_found"},
            ) from error

    async def _provider_access(self, build: Build) -> tuple[str, str, GitHubInstallation]:
        try:
            async with self._sessions() as session, session.begin():
                integrations = SQLAlchemyConnectedRepositoryStore(session)
                source_control_queries = SQLAlchemySourceControlQueries(session)
                repository = await integrations.get_repository_state(
                    project_id=build.project_id,
                    repository_id=build.repository_id,
                )
                if repository is None or not repository.connected:
                    raise ExternalBuildProviderFailure("repository_disconnected", retryable=False)
                access = await get_repository_provider_access(
                    source_control_queries,
                    project_id=build.project_id,
                    repository_id=build.repository_id,
                )
                return (
                    access.slug,
                    repository.default_branch,
                    GitHubInstallation(access.installation.installation_id),
                )
        except HubApplicationError as error:
            raise ExternalBuildProviderFailure(
                error.code,
                retryable=error.code not in _NON_RETRYABLE_ACCESS_ERRORS,
            ) from error

    async def _workflow_id(self, credential: GitHubInstallation, repository_slug: str) -> str:
        try:
            workflows = await self._github.list_workflows(credential, repository_slug)
        except HubApplicationError as error:
            raise ExternalBuildProviderFailure(
                "customer_workflow_discovery_failed",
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
            raise ExternalBuildProviderFailure("customer_workflow_not_configured", retryable=False)
        return workflow.id

    @staticmethod
    def _require_customer_build(build: Build) -> None:
        if build.execution_strategy is not BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS:
            raise ExternalBuildProviderFailure("build_execution_strategy_mismatch", retryable=False)
