"""Read current GitHub and source operation inputs from the Worker database boundary."""

from uuid import UUID

from ownlayer_contracts.github_access import (
    GitHubDeploymentExecutionRequest,
    GitHubRepositoryExecutionRequest,
)
from ownlayer_contracts.source_control import (
    PrivateRepositoryCreationExecutionContext,
    SourceControlExecutionContextRequest,
    SourceImportExecutionContext,
    SourceImportReviewRequest,
    SourceImportReviewResult,
    SourcePreparationExecutionContext,
    SourcePreparationExecutionRequest,
)
from worker.errors import WorkerFailure
from worker.jobs.source_control.contracts import (
    ExternalSourceOperationExecution,
    GitHubDeploymentEnvironment,
    GitHubDeploymentExecutionContext,
    GitHubExecutionContextReader,
    GitHubRepositoryExecutionContext,
)
from worker.persistence.execution_contexts import (
    SQLAlchemyWorkerExecutionContexts,
    WorkerExecutionContextUnavailable,
)


class WorkerExternalSourceOperationExecution(ExternalSourceOperationExecution):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def load_creation(
        self, creation_id: UUID
    ) -> PrivateRepositoryCreationExecutionContext | None:
        return await self._contexts.private_repository_creation(
            SourceControlExecutionContextRequest(operation_id=creation_id)
        )

    async def load_import(self, import_id: UUID) -> SourceImportExecutionContext | None:
        return await self._contexts.source_import(
            SourceControlExecutionContextRequest(operation_id=import_id)
        )

    async def review_import_files(
        self, request: SourceImportReviewRequest
    ) -> SourceImportReviewResult:
        try:
            return await self._contexts.review_source_import(request)
        except WorkerExecutionContextUnavailable as error:
            raise WorkerFailure(
                "source_import_review_required",
                "Source import review is no longer current",
                kind="conflict",
            ) from error

    async def load_preparation(
        self, *, preparation_id: UUID, project_id: UUID, generation: int
    ) -> SourcePreparationExecutionContext | None:
        return await self._contexts.source_preparation(
            SourcePreparationExecutionRequest(
                preparation_id=preparation_id,
                project_id=project_id,
                generation=generation,
            )
        )


class WorkerGitHubExecutionContextReader(GitHubExecutionContextReader):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def repository(
        self, *, project_id: UUID, repository_id: UUID
    ) -> GitHubRepositoryExecutionContext:
        try:
            context = await self._contexts.github_repository(
                GitHubRepositoryExecutionRequest(
                    project_id=project_id,
                    repository_id=repository_id,
                )
            )
        except WorkerExecutionContextUnavailable as error:
            raise WorkerFailure(
                "repository_not_found",
                "GitHub execution context is unavailable",
                kind="not_found",
            ) from error
        return GitHubRepositoryExecutionContext(
            context.slug,
            context.default_branch,
            context.installation_id,
        )

    async def deployment(
        self, *, project_id: UUID, repository_id: UUID, environment_id: UUID
    ) -> GitHubDeploymentExecutionContext:
        try:
            context = await self._contexts.github_deployment(
                GitHubDeploymentExecutionRequest(
                    project_id=project_id,
                    repository_id=repository_id,
                    environment_id=environment_id,
                )
            )
        except WorkerExecutionContextUnavailable as error:
            raise WorkerFailure(
                "connector_disconnected",
                "GitHub authorization is unavailable",
                kind="conflict",
            ) from error
        return GitHubDeploymentExecutionContext(
            slug=context.slug,
            default_branch=context.default_branch,
            installation_id=context.installation_id,
            environment=GitHubDeploymentEnvironment(
                id=context.environment.environment_id,
                name=context.environment.name,
                domain=context.environment.domain,
            ),
            configuration_commit_sha=context.configuration_commit_sha,
        )
