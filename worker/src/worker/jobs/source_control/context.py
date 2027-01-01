"""Read authorized execution inputs from Backend's private facade API."""

from typing import Never
from uuid import UUID

import httpx
from pydantic import BaseModel

from ownlayer_contracts.github_access import (
    GitHubDeploymentExecutionContext as GitHubDeploymentExecutionContextMessage,
)
from ownlayer_contracts.github_access import (
    GitHubDeploymentExecutionRequest,
    GitHubRepositoryExecutionRequest,
)
from ownlayer_contracts.github_access import (
    GitHubRepositoryExecutionContext as GitHubRepositoryExecutionContextMessage,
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
from worker.backend_client import BackendClient
from worker.errors import WorkerFailure
from worker.jobs.source_control.contracts import (
    ExternalSourceOperationExecution,
    GitHubDeploymentEnvironment,
    GitHubDeploymentExecutionContext,
    GitHubExecutionContextReader,
    GitHubRepositoryExecutionContext,
)


class BackendExternalSourceOperationExecution(ExternalSourceOperationExecution):
    def __init__(self, client: BackendClient) -> None:
        self._client = client

    async def load_creation(
        self, creation_id: UUID
    ) -> PrivateRepositoryCreationExecutionContext | None:
        return await self._read(
            "/internal/source-control/repository-creations/context",
            SourceControlExecutionContextRequest(operation_id=creation_id),
            PrivateRepositoryCreationExecutionContext,
            missing_is_stale=True,
        )

    async def load_import(self, import_id: UUID) -> SourceImportExecutionContext | None:
        return await self._read(
            "/internal/source-control/imports/context",
            SourceControlExecutionContextRequest(operation_id=import_id),
            SourceImportExecutionContext,
            missing_is_stale=True,
        )

    async def review_import_files(
        self, request: SourceImportReviewRequest
    ) -> SourceImportReviewResult:
        try:
            response = await self._client.post(
                "/internal/source-control/imports/review-paths",
                request,
                timeout=httpx.Timeout(10.0, connect=2.0),
            )
        except httpx.HTTPError as error:
            raise WorkerFailure(
                "source_import_review_unavailable",
                "Backend source-import review could not be reached",
                kind="unavailable",
            ) from error
        return _validated_response(
            response, SourceImportReviewResult, component="source-import-review"
        )

    async def load_preparation(
        self, *, preparation_id: UUID, project_id: UUID, generation: int
    ) -> SourcePreparationExecutionContext | None:
        return await self._read(
            "/internal/source-control/preparations/context",
            SourcePreparationExecutionRequest(
                preparation_id=preparation_id,
                project_id=project_id,
                generation=generation,
            ),
            SourcePreparationExecutionContext,
            missing_is_stale=True,
        )

    async def _read[ContextT: BaseModel](
        self, url: str, request: BaseModel, model: type[ContextT], *, missing_is_stale: bool
    ) -> ContextT | None:
        timeout = httpx.Timeout(10.0, connect=2.0)
        try:
            response = await self._client.post(url, request, timeout=timeout)
        except httpx.HTTPError as error:
            raise WorkerFailure(
                "source_control_context_unavailable",
                "Backend source-control context could not be reached",
                kind="unavailable",
            ) from error
        if response.status_code == 404:
            return None if missing_is_stale else _github_context_error("repository_not_found")
        if response.status_code == 409:
            raise WorkerFailure(
                "connector_disconnected",
                "GitHub authorization is no longer available",
                kind="conflict",
            )
        return _validated_response(response, model, component="source-control")


class BackendGitHubExecutionContextReader(GitHubExecutionContextReader):
    def __init__(self, client: BackendClient) -> None:
        self._client = client

    async def repository(
        self, *, project_id: UUID, repository_id: UUID
    ) -> GitHubRepositoryExecutionContext:
        context = await self._read(
            "/internal/source-control/github/repository-context",
            GitHubRepositoryExecutionRequest(project_id=project_id, repository_id=repository_id),
            GitHubRepositoryExecutionContextMessage,
        )
        return GitHubRepositoryExecutionContext(
            context.slug, context.default_branch, context.installation_id
        )

    async def deployment(
        self, *, project_id: UUID, repository_id: UUID, environment_id: UUID
    ) -> GitHubDeploymentExecutionContext:
        context = await self._read(
            "/internal/source-control/github/deployment-context",
            GitHubDeploymentExecutionRequest(
                project_id=project_id,
                repository_id=repository_id,
                environment_id=environment_id,
            ),
            GitHubDeploymentExecutionContextMessage,
        )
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

    async def _read[ContextT: BaseModel](
        self, url: str, request: BaseModel, model: type[ContextT]
    ) -> ContextT:
        try:
            response = await self._client.post(
                url, request, timeout=httpx.Timeout(10.0, connect=2.0)
            )
        except httpx.HTTPError as error:
            raise WorkerFailure(
                "github_execution_context_unavailable",
                "Backend GitHub execution context could not be reached",
                kind="unavailable",
            ) from error
        if response.status_code == 404:
            raise WorkerFailure(
                "repository_not_found", "GitHub execution context is unavailable", kind="not_found"
            )
        if response.status_code == 409:
            raise WorkerFailure(
                "connector_disconnected", "GitHub authorization is unavailable", kind="conflict"
            )
        return _validated_response(response, model, component="GitHub")


def _validated_response[ContextT: BaseModel](
    response: httpx.Response, model: type[ContextT], *, component: str
) -> ContextT:
    try:
        response.raise_for_status()
        return model.model_validate_json(response.content)
    except httpx.HTTPStatusError as error:
        raise WorkerFailure(
            f"{component.casefold().replace('-', '_')}_context_unavailable",
            f"Backend rejected {component} execution context",
            kind="unavailable" if response.status_code >= 500 else "conflict",
        ) from error
    except ValueError as error:
        raise WorkerFailure(
            f"{component.casefold().replace('-', '_')}_context_invalid",
            f"Backend returned invalid {component} execution context",
            kind="conflict",
        ) from error


def _github_context_error(code: str) -> Never:
    raise WorkerFailure(code, "GitHub execution context is unavailable", kind="not_found")
