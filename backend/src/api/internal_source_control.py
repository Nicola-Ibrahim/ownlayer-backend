"""Private service-only API for accepted GitHub execution inputs."""

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, HTTPException, Response

from api.internal_server_verification import WorkerContextSettings, _authenticate_worker
from backend_core.authorization.contracts import AuthorizationDenied
from backend_core.result import Result
from hub.application.shared.errors import HubApplicationError
from hub.source_control_execution_contracts import SourceControlExecution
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


@router.post(
    "/internal/source-control/preview-cleanup/candidates",
    response_model=PreviewCleanupCandidates,
)
@inject
async def preview_cleanup_candidates(
    request: PreviewCleanupCandidatesRequest,
    execution: FromDishka[SourceControlExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> PreviewCleanupCandidates:
    _require_source_control_enabled(response)
    await _authenticate_worker(authorization)
    result = await execution.get_preview_cleanup_candidates(request)
    return _context_result(result)


@router.post(
    "/internal/source-control/preview-cleanup/pull-request-candidates",
    response_model=PullRequestPreviewCleanupCandidates,
)
@inject
async def pull_request_preview_cleanup_candidates(
    request: PullRequestPreviewCleanupRequest,
    execution: FromDishka[SourceControlExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> PullRequestPreviewCleanupCandidates:
    _require_source_control_enabled(response)
    await _authenticate_worker(authorization)
    result = await execution.get_pull_request_preview_cleanup_candidates(request)
    return _context_result(result)


@router.post(
    "/internal/source-control/github/repository-context",
    response_model=GitHubRepositoryExecutionContext,
)
@inject
async def github_repository_context(
    request: GitHubRepositoryExecutionRequest,
    execution: FromDishka[SourceControlExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> GitHubRepositoryExecutionContext:
    _require_source_control_enabled(response)
    await _authenticate_worker(authorization)
    return _context_result(await execution.get_github_repository_execution_context(request))


@router.post(
    "/internal/source-control/github/deployment-context",
    response_model=GitHubDeploymentExecutionContext,
)
@inject
async def github_deployment_context(
    request: GitHubDeploymentExecutionRequest,
    execution: FromDishka[SourceControlExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> GitHubDeploymentExecutionContext:
    _require_source_control_enabled(response)
    await _authenticate_worker(authorization)
    return _context_result(await execution.get_github_deployment_execution_context(request))


@router.post(
    "/internal/source-control/repository-creations/context",
    response_model=PrivateRepositoryCreationExecutionContext,
)
@inject
async def private_repository_creation_context(
    request: SourceControlExecutionContextRequest,
    execution: FromDishka[SourceControlExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> PrivateRepositoryCreationExecutionContext:
    _require_source_control_enabled(response)
    await _authenticate_worker(authorization)
    result = await execution.get_private_repository_creation_context(request.operation_id)
    return _context_result(result)


@router.post(
    "/internal/source-control/imports/context", response_model=SourceImportExecutionContext
)
@inject
async def source_import_context(
    request: SourceControlExecutionContextRequest,
    execution: FromDishka[SourceControlExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> SourceImportExecutionContext:
    _require_source_control_enabled(response)
    await _authenticate_worker(authorization)
    result = await execution.get_source_import_context(request.operation_id)
    return _context_result(result)


@router.post(
    "/internal/source-control/imports/review-paths",
    response_model=SourceImportReviewResult,
)
@inject
async def review_source_import_files(
    request: SourceImportReviewRequest,
    execution: FromDishka[SourceControlExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> SourceImportReviewResult:
    _require_source_control_enabled(response)
    await _authenticate_worker(authorization)
    return _context_result(await execution.review_source_import_files(request))


@router.post(
    "/internal/source-control/preparations/context",
    response_model=SourcePreparationExecutionContext,
)
@inject
async def source_preparation_context(
    request: SourcePreparationExecutionRequest,
    execution: FromDishka[SourceControlExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> SourcePreparationExecutionContext:
    _require_source_control_enabled(response)
    await _authenticate_worker(authorization)
    result = await execution.get_source_preparation_context(request)
    return _context_result(result)


def _require_source_control_enabled(response: Response) -> None:
    response.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache"})
    if not WorkerContextSettings().source_control_execution_enabled:
        raise HTTPException(
            status_code=503,
            detail="Source-control execution is disabled",
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )


def _context_result[ContextT](result: Result[ContextT]) -> ContextT:
    if result.is_ok:
        return result.value
    error = result.failure.error
    if isinstance(error, AuthorizationDenied):
        raise HTTPException(
            status_code=403,
            detail="Execution context is unavailable",
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    if isinstance(error, HubApplicationError):
        status = {
            "not_found": 404,
            "conflict": 409,
            "invalid": 422,
            "forbidden": 403,
            "unavailable": 503,
            "upstream_failure": 503,
            "internal": 503,
            "response_too_large": 502,
        }[error.kind]
        raise HTTPException(
            status_code=status,
            detail=error.message,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    raise HTTPException(
        status_code=503,
        detail="Execution context is temporarily unavailable",
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )
