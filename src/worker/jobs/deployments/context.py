"""Read deployment database credentials from an authenticated Backend context."""

from uuid import UUID

import httpx
from pydantic import BaseModel, SecretStr

from ownlayer_contracts.preview_cleanup import (
    PreviewCleanupCandidates,
    PreviewCleanupCandidatesRequest,
    PullRequestPreviewCleanupCandidates,
    PullRequestPreviewCleanupRequest,
)
from ownlayer_contracts.resources import DatabaseRuntimeContext, DatabaseRuntimeContextRequest
from worker.errors import WorkerFailure
from worker.jobs.deployments.contracts import DeploymentDatabaseContextReader
from worker.jobs.deployments.maintenance import (
    EnvironmentCleanupCandidate,
    PreviewCleanupCandidate,
    PreviewCleanupExecution,
)
from worker.jobs.source_control.contracts import GitHubInstallation


class BackendDeploymentDatabaseContextReader(DeploymentDatabaseContextReader):
    def __init__(self, base_url: str, token: SecretStr) -> None:
        self._url = f"{base_url.rstrip('/')}/internal/deployments/database-context"
        self._token = token

    async def get(self, request: DatabaseRuntimeContextRequest) -> DatabaseRuntimeContext:
        timeout = httpx.Timeout(5.0, connect=2.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                self._url,
                json=request.model_dump(mode="json"),
                headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
            )
            response.raise_for_status()
            return DatabaseRuntimeContext.model_validate_json(response.content)


class BackendPreviewCleanupExecution(PreviewCleanupExecution):
    def __init__(self, base_url: str, token: SecretStr) -> None:
        root = base_url.rstrip("/")
        self._candidates_url = f"{root}/internal/source-control/preview-cleanup/candidates"
        self._pull_request_url = (
            f"{root}/internal/source-control/preview-cleanup/pull-request-candidates"
        )
        self._token = token

    async def list_candidates(
        self, *, after: UUID | None, limit: int
    ) -> tuple[PreviewCleanupCandidate, ...]:
        response = await self._read(
            self._candidates_url,
            PreviewCleanupCandidatesRequest(after=after, limit=limit),
            PreviewCleanupCandidates,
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
        response = await self._read(
            self._pull_request_url,
            PullRequestPreviewCleanupRequest(
                provider_repository_id=provider_repository_id,
                pull_request_number=pull_request_number,
            ),
            PullRequestPreviewCleanupCandidates,
        )
        return tuple(
            EnvironmentCleanupCandidate(
                environment_id=item.environment_id,
                project_id=item.project_id,
            )
            for item in response.items
        )

    async def _read[RequestT: BaseModel, ResponseT: BaseModel](
        self,
        url: str,
        request: RequestT,
        model: type[ResponseT],
    ) -> ResponseT:
        timeout = httpx.Timeout(10.0, connect=2.0)
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                response = await client.post(
                    url,
                    json=request.model_dump(mode="json"),
                    headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
                )
                response.raise_for_status()
                return model.model_validate_json(response.content)
        except httpx.HTTPStatusError as error:
            raise WorkerFailure(
                "preview_cleanup_context_unavailable",
                "Backend preview cleanup context is unavailable",
                kind="unavailable" if error.response.status_code >= 500 else "conflict",
            ) from error
        except httpx.HTTPError as error:
            raise WorkerFailure(
                "preview_cleanup_context_unavailable",
                "Backend preview cleanup context could not be reached",
                kind="unavailable",
            ) from error
        except ValueError as error:
            raise WorkerFailure(
                "preview_cleanup_context_invalid",
                "Backend returned invalid preview cleanup context",
                kind="conflict",
            ) from error


class DisabledPreviewCleanupExecution(PreviewCleanupExecution):
    async def list_candidates(
        self, *, after: UUID | None, limit: int
    ) -> tuple[PreviewCleanupCandidate, ...]:
        del after, limit
        return ()

    async def pull_request_preview_instances(
        self, *, provider_repository_id: str, pull_request_number: int
    ) -> tuple[EnvironmentCleanupCandidate, ...]:
        del provider_repository_id, pull_request_number
        return ()
