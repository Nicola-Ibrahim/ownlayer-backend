"""Customer-owned GitHub Actions adapter for durable application builds."""

from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from hub.domain.delivery.image_build import ImageBuild, ImageBuildExecutionStrategy
from worker.errors import WorkerFailure
from worker.jobs.builds.contracts import (
    CustomerWorkflowImageBuildProvider,
    ExternalImageBuildObservation,
    ExternalImageBuildProviderFailure,
)
from worker.jobs.source_control.contracts import GitHubExecutionContextReader, GitHubInstallation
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


class GitHubActionsImageBuildProvider(CustomerWorkflowImageBuildProvider):
    def __init__(
        self,
        access: GitHubExecutionContextReader | None,
        github: GitHubWorkflowProvider,
        deployments: GitHubDeploymentProvider,
    ) -> None:
        self._access = access
        self._github = github
        self._deployments = deployments

    async def dispatch(self, build: ImageBuild) -> str | None:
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
        except WorkerFailure as error:
            raise ExternalImageBuildProviderFailure(
                "customer_workflow_dispatch_failed",
                retryable=error.kind in {"unavailable", "upstream_failure"},
                side_effect_may_have_started=True,
            ) from error

    async def observe(self, build: ImageBuild) -> ExternalImageBuildObservation:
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
                return ExternalImageBuildObservation.from_provider(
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
                return ExternalImageBuildObservation.from_provider(
                    run_id=run.id,
                    status=status,
                    image_digest=None,
                    observed_at=datetime.now(UTC),
                )
            if run.conclusion != "success":
                return ExternalImageBuildObservation.from_provider(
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
                return ExternalImageBuildObservation.from_provider(
                    run_id=run.id,
                    status="awaiting_result",
                    image_digest=None,
                    observed_at=datetime.now(UTC),
                )
            if build.service_configuration is None:
                raise ExternalImageBuildProviderFailure(
                    "build_service_configuration_missing",
                    retryable=False,
                )
            return ExternalImageBuildObservation.from_provider(
                run_id=run.id,
                status="succeeded",
                image_digest=image_digest,
                observed_at=datetime.now(UTC),
                image_repository=(
                    f"{slug.split('/', maxsplit=1)[0].casefold()}/"
                    f"{build.service_configuration.service_name}"
                ),
            )
        except WorkerFailure as error:
            raise ExternalImageBuildProviderFailure(
                "customer_workflow_observation_failed",
                retryable=error.kind in {"unavailable", "upstream_failure"},
            ) from error

    async def cancel(self, build: ImageBuild) -> bool:
        self._require_customer_build(build)
        slug, _, credential = await self._provider_access(build)
        workflow_id = await self._workflow_id(credential, slug)
        try:
            if build.external_workflow_run_id is not None:
                try:
                    run = await self._github.get_workflow_run(
                        credential, slug, build.external_workflow_run_id
                    )
                except WorkerFailure as error:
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
        except WorkerFailure as error:
            raise ExternalImageBuildProviderFailure(
                "customer_workflow_cancellation_failed",
                retryable=error.kind in {"unavailable", "upstream_failure", "not_found"},
            ) from error

    async def _provider_access(self, build: ImageBuild) -> tuple[str, str, GitHubInstallation]:
        if self._access is None:
            raise ExternalImageBuildProviderFailure(
                "customer_workflow_access_unavailable", retryable=False
            )
        try:
            access = await self._access.repository(
                project_id=build.project_id, repository_id=build.repository_id
            )
            return (
                access.slug,
                access.default_branch,
                GitHubInstallation(access.installation_id),
            )
        except WorkerFailure as error:
            raise ExternalImageBuildProviderFailure(
                error.code,
                retryable=error.code not in _NON_RETRYABLE_ACCESS_ERRORS,
            ) from error

    async def _workflow_id(self, credential: GitHubInstallation, repository_slug: str) -> str:
        try:
            workflows = await self._github.list_workflows(credential, repository_slug)
        except WorkerFailure as error:
            raise ExternalImageBuildProviderFailure(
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
            raise ExternalImageBuildProviderFailure(
                "customer_workflow_not_configured", retryable=False
            )
        return workflow.id

    @staticmethod
    def _require_customer_build(build: ImageBuild) -> None:
        if build.execution_strategy is not ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS:
            raise ExternalImageBuildProviderFailure(
                "build_execution_strategy_mismatch", retryable=False
            )
