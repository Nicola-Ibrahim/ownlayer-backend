"""Private application entry point for Worker source-control results."""

from abc import ABC, abstractmethod
from uuid import UUID

from backend_core.result import Result
from ownlayer_contracts.github_access import (
    GitHubDeploymentExecutionContext,
    GitHubDeploymentExecutionRequest,
    GitHubRepositoryExecutionContext,
    GitHubRepositoryExecutionRequest,
)
from ownlayer_contracts.preview_cleanup import (
    PreviewCleanupCandidates,
    PreviewCleanupCandidatesRequest,
    PullRequestPreviewCleanupCandidates,
    PullRequestPreviewCleanupRequest,
)
from ownlayer_contracts.source_control import (
    PrivateRepositoryCreationExecutionContext,
    PrivateRepositoryCreationResultMessage,
    SourceImportExecutionContext,
    SourceImportResultMessage,
    SourceImportReviewRequest,
    SourceImportReviewResult,
    SourcePreparationExecutionContext,
    SourcePreparationExecutionRequest,
    SourcePreparationResultMessage,
)


class SourceControlExecution(ABC):
    @abstractmethod
    async def get_preview_cleanup_candidates(
        self, request: PreviewCleanupCandidatesRequest
    ) -> Result[PreviewCleanupCandidates]: ...

    @abstractmethod
    async def get_pull_request_preview_cleanup_candidates(
        self, request: PullRequestPreviewCleanupRequest
    ) -> Result[PullRequestPreviewCleanupCandidates]: ...

    @abstractmethod
    async def get_github_repository_execution_context(
        self, request: GitHubRepositoryExecutionRequest
    ) -> Result[GitHubRepositoryExecutionContext]: ...

    @abstractmethod
    async def get_github_deployment_execution_context(
        self, request: GitHubDeploymentExecutionRequest
    ) -> Result[GitHubDeploymentExecutionContext]: ...

    @abstractmethod
    async def get_private_repository_creation_context(
        self, creation_id: UUID
    ) -> Result[PrivateRepositoryCreationExecutionContext]: ...

    @abstractmethod
    async def get_source_import_context(
        self, import_id: UUID
    ) -> Result[SourceImportExecutionContext]: ...

    @abstractmethod
    async def review_source_import_files(
        self, request: SourceImportReviewRequest
    ) -> Result[SourceImportReviewResult]: ...

    @abstractmethod
    async def get_source_preparation_context(
        self, request: SourcePreparationExecutionRequest
    ) -> Result[SourcePreparationExecutionContext]: ...

    @abstractmethod
    async def apply_private_repository_creation_result(
        self, message: PrivateRepositoryCreationResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def apply_source_import_result(
        self, message: SourceImportResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def apply_source_preparation_result(
        self, message: SourcePreparationResultMessage
    ) -> Result[None]: ...
