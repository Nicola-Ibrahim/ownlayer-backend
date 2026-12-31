"""Read connector-scoped source in a short database phase, then call GitHub."""

from ownlayer_contracts.delivery import ImageBuildExecutionContext
from worker.errors import WorkerFailure
from worker.jobs.builds.contracts import (
    ImageBuildSourceFailure,
    ImageBuildSourceProvider,
)
from worker.jobs.source_control.contracts import GitHubExecutionContextReader, GitHubInstallation
from worker.providers.github.contracts import GitHubSourceArchive, GitHubSourceProvider

_NON_RETRYABLE_SOURCE_ERRORS = {
    "repository_not_found",
    "repository_disconnected",
    "connector_disconnected",
    "connector_credential_invalid",
    "connector_credential_unavailable",
}


class GitHubImageBuildSourceProvider(ImageBuildSourceProvider):
    def __init__(
        self,
        access: GitHubExecutionContextReader | None,
        github: GitHubSourceProvider,
    ) -> None:
        self._access = access
        self._github = github

    async def source_archive(self, build: ImageBuildExecutionContext) -> GitHubSourceArchive:
        if self._access is None:
            raise ImageBuildSourceFailure("source_access_unavailable", retryable=False)
        try:
            access = await self._access.repository(
                project_id=build.project_id,
                repository_id=build.repository_id,
            )
        except WorkerFailure as error:
            raise ImageBuildSourceFailure(
                "source_access_unavailable",
                retryable=error.code not in _NON_RETRYABLE_SOURCE_ERRORS,
            ) from error

        try:
            archive = await self._github.get_source_archive(
                GitHubInstallation(access.installation_id),
                access.slug,
                build.source_commit_sha,
            )
        except WorkerFailure as error:
            raise ImageBuildSourceFailure(
                "source_provider_unavailable",
                retryable=error.kind in {"unavailable", "upstream_failure"},
            ) from error
        if archive.source_revision != build.source_commit_sha:
            raise ImageBuildSourceFailure("source_revision_mismatch", retryable=False)
        return archive
