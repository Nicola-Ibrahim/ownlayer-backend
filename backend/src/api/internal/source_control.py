"""Private Worker context endpoints for source control execution."""

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Depends

from api.internal.auth import worker_authentication
from api.internal.responses import context_result
from hub.application.source_control.get_execution_context import (
    GetPrivateRepositoryCreationContextCommand,
    GetSourceImportContextCommand,
    GetSourcePreparationContextCommand,
    ReviewSourceImportFilesCommand,
)
from hub.application.source_control.get_github_execution_context import (
    GetGitHubDeploymentExecutionContextCommand,
    GetGitHubRepositoryExecutionContextCommand,
)
from hub.application.source_control.get_preview_cleanup_context import (
    GetPreviewCleanupCandidatesCommand,
    GetPullRequestPreviewCleanupCandidatesCommand,
)
from hub.contracts import HubFacade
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
    SourceControlExecutionContextRequest,
    SourceImportExecutionContext,
    SourceImportReviewRequest,
    SourceImportReviewResult,
    SourcePreparationExecutionContext,
    SourcePreparationExecutionRequest,
)

router = APIRouter()
_worker = worker_authentication(
    "source_control_execution_enabled", "Source-control execution is disabled"
)


@router.post(
    "/internal/source-control/preview-cleanup/candidates",
    response_model=PreviewCleanupCandidates,
)
@inject
async def preview_cleanup_candidates(
    request: PreviewCleanupCandidatesRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> PreviewCleanupCandidates:
    return context_result(
        await facade.execute_internal(GetPreviewCleanupCandidatesCommand(request=request))
    )


@router.post(
    "/internal/source-control/preview-cleanup/pull-request-candidates",
    response_model=PullRequestPreviewCleanupCandidates,
)
@inject
async def pull_request_preview_cleanup_candidates(
    request: PullRequestPreviewCleanupRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> PullRequestPreviewCleanupCandidates:
    return context_result(
        await facade.execute_internal(
            GetPullRequestPreviewCleanupCandidatesCommand(request=request)
        )
    )


@router.post(
    "/internal/source-control/github/repository-context",
    response_model=GitHubRepositoryExecutionContext,
)
@inject
async def github_repository_context(
    request: GitHubRepositoryExecutionRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> GitHubRepositoryExecutionContext:
    command = GetGitHubRepositoryExecutionContextCommand(request=request)
    return context_result(await facade.execute_internal(command))


@router.post(
    "/internal/source-control/github/deployment-context",
    response_model=GitHubDeploymentExecutionContext,
)
@inject
async def github_deployment_context(
    request: GitHubDeploymentExecutionRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> GitHubDeploymentExecutionContext:
    command = GetGitHubDeploymentExecutionContextCommand(request=request)
    return context_result(await facade.execute_internal(command))


@router.post(
    "/internal/source-control/repository-creations/context",
    response_model=PrivateRepositoryCreationExecutionContext,
)
@inject
async def private_repository_creation_context(
    request: SourceControlExecutionContextRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> PrivateRepositoryCreationExecutionContext:
    command = GetPrivateRepositoryCreationContextCommand(creation_id=request.operation_id)
    return context_result(await facade.execute_internal(command))


@router.post(
    "/internal/source-control/imports/context", response_model=SourceImportExecutionContext
)
@inject
async def source_import_context(
    request: SourceControlExecutionContextRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> SourceImportExecutionContext:
    command = GetSourceImportContextCommand(import_id=request.operation_id)
    return context_result(await facade.execute_internal(command))


@router.post(
    "/internal/source-control/imports/review-paths",
    response_model=SourceImportReviewResult,
)
@inject
async def review_source_import_files(
    request: SourceImportReviewRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> SourceImportReviewResult:
    return context_result(
        await facade.execute_internal(ReviewSourceImportFilesCommand(request=request))
    )


@router.post(
    "/internal/source-control/preparations/context",
    response_model=SourcePreparationExecutionContext,
)
@inject
async def source_preparation_context(
    request: SourcePreparationExecutionRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> SourcePreparationExecutionContext:
    command = GetSourcePreparationContextCommand(request=request)
    return context_result(await facade.execute_internal(command))
