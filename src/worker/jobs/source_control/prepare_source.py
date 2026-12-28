"""Execute a claimed source preparation without holding database locks."""

import re
from datetime import UTC, datetime
from uuid import UUID

from hub.application.interfaces.source_control import SourceArchiveInspector
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.source.inspection import inspect_source_archive
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.errors import DomainError
from worker.jobs.source_control.contracts import (
    SourcePreparationClaim,
    SourcePreparationExecutionQueue,
)
from worker.providers.github.contracts import GitHubSourceProvider

_FAILURE_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")


class PrepareSourceJob:
    def __init__(
        self,
        queue: SourcePreparationExecutionQueue,
        github: GitHubSourceProvider,
        inspector: SourceArchiveInspector,
    ) -> None:
        self._queue = queue
        self._github = github
        self._inspector = inspector

    async def execute(self, *, preparation_id: UUID, generation: int) -> bool:
        claim = await self._queue.claim_candidate(
            preparation_id=preparation_id, generation=generation
        )
        if claim is None:
            return False
        if claim.unavailable_code is not None:
            return await self._fail(claim, claim.unavailable_code, retryable=False)
        if claim.repository is None or claim.credential is None:
            return await self._fail(claim, "connector_credentials_unavailable", retryable=False)

        try:
            commit = await self._github.resolve_commit(
                claim.credential, claim.repository.value, claim.preparation.requested_ref
            )
            revision = SourceRevision(commit.sha)
            archive = await self._github.get_source_archive(
                claim.credential, claim.repository.value, revision
            )
            if archive.source_revision != revision:
                return await self._fail(claim, "source_revision_mismatch", retryable=False)
            inspection = await inspect_source_archive(
                self._inspector,
                archive.content,
                revision,
                requested_application_module=claim.preparation.application_module,
                requested_dependency_manifest_path=claim.preparation.dependency_manifest_path,
            )
            updated = claim.preparation.succeed(
                token=claim.claim_token,
                now=datetime.now(UTC),
                result=inspection,
            )
            return await self._queue.persist_transition(
                expected=claim, updated=updated, available_at=None
            )
        except HubApplicationError as error:
            return await self._fail(
                claim,
                _failure_code(error.code),
                retryable=error.kind in {"unavailable", "upstream_failure"},
            )
        except DomainError:
            return await self._fail(claim, "source_inspection_invalid", retryable=False)
        except Exception:
            return await self._fail(claim, "source_preparation_failed", retryable=True)

    async def _fail(
        self, claim: SourcePreparationClaim, error_code: str, *, retryable: bool
    ) -> bool:
        try:
            updated = claim.preparation.fail(
                token=claim.claim_token,
                now=datetime.now(UTC),
                error_code=error_code,
                retryable=retryable,
            )
        except DomainError:
            return False
        return await self._queue.persist_transition(
            expected=claim,
            updated=updated,
            available_at=(updated.next_attempt_at if updated.status.value == "pending" else None),
        )


def _failure_code(value: str) -> str:
    if _FAILURE_CODE.fullmatch(value):
        return value
    return "provider_failure"
