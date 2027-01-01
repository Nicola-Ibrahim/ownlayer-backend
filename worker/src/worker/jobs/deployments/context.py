"""Read deployment database credentials from an authenticated Backend context."""

from uuid import UUID

from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentContextRequest,
    DeploymentRuntimeContext,
    DeploymentRuntimeContextRequest,
)
from ownlayer_contracts.preview_cleanup import (
    PreviewCleanupCandidatesRequest,
    PullRequestPreviewCleanupRequest,
)
from ownlayer_contracts.resources import DatabaseRuntimeContext, DatabaseRuntimeContextRequest
from worker.errors import WorkerFailure
from worker.jobs.deployments.contracts import (
    CustomerWorkflowDeploymentContextReader,
    DeploymentDatabaseContextReader,
    DeploymentRuntimeContextReader,
)
from worker.jobs.deployments.maintenance import (
    EnvironmentCleanupCandidate,
    PreviewCleanupCandidate,
    PreviewCleanupExecution,
)
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.persistence.execution_contexts import (
    SQLAlchemyWorkerExecutionContexts,
    WorkerExecutionContextUnavailable,
)


class WorkerDeploymentDatabaseContextReader(DeploymentDatabaseContextReader):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def get(self, request: DatabaseRuntimeContextRequest) -> DatabaseRuntimeContext:
        try:
            return await self._contexts.database_runtime(request)
        except WorkerExecutionContextUnavailable as error:
            raise WorkerFailure(
                "deployment_dependency_unavailable",
                "Deployment database access is not available",
                kind="conflict",
            ) from error


class WorkerDeploymentRuntimeContextReader(DeploymentRuntimeContextReader):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def get(self, request: DeploymentRuntimeContextRequest) -> DeploymentRuntimeContext:
        try:
            return await self._contexts.deployment_runtime(request)
        except WorkerExecutionContextUnavailable as error:
            raise WorkerFailure(
                "deployment_runtime_context_unavailable",
                "Deployment runtime inputs are no longer current",
                kind="conflict",
            ) from error


class WorkerCustomerWorkflowDeploymentContextReader(CustomerWorkflowDeploymentContextReader):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def get(
        self, request: CustomerWorkflowDeploymentContextRequest
    ) -> CustomerWorkflowDeploymentContext:
        try:
            return await self._contexts.customer_workflow_deployment(request)
        except WorkerExecutionContextUnavailable as error:
            raise WorkerFailure(
                "customer_deployment_context_unavailable",
                "Customer workflow inputs are no longer current",
                kind="conflict",
            ) from error


class WorkerPreviewCleanupExecution(PreviewCleanupExecution):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def list_candidates(
        self, *, after: UUID | None, limit: int
    ) -> tuple[PreviewCleanupCandidate, ...]:
        response = await self._contexts.preview_cleanup_candidates(
            PreviewCleanupCandidatesRequest(after=after, limit=limit)
        )
        return tuple(
            PreviewCleanupCandidate(
                environment_id=item.environment_id,
                project_id=item.project_id,
                pull_request_number=item.pull_request_number,
                installation=(
                    None
                    if item.installation_id is None
                    else GitHubInstallation(item.installation_id)
                ),
                repository_slug=item.repository_slug,
            )
            for item in response.items
        )

    async def pull_request_preview_instances(
        self, *, provider_repository_id: str, pull_request_number: int
    ) -> tuple[EnvironmentCleanupCandidate, ...]:
        response = await self._contexts.pull_request_preview_cleanup_candidates(
            PullRequestPreviewCleanupRequest(
                provider_repository_id=provider_repository_id,
                pull_request_number=pull_request_number,
            )
        )
        return tuple(
            EnvironmentCleanupCandidate(
                environment_id=item.environment_id,
                project_id=item.project_id,
            )
            for item in response.items
        )
