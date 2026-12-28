"""Read connector-scoped source in a short database phase, then call GitHub."""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)
from hub.domain.delivery.build import Build
from hub.infra.persistence.source_control.connections import (
    SQLAlchemySourceControlQueries,
)
from worker.jobs.builds.contracts import (
    BuildSourceFailure,
    BuildSourceProvider,
)
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubSourceArchive, GitHubSourceProvider

_NON_RETRYABLE_SOURCE_ERRORS = {
    "repository_not_found",
    "repository_disconnected",
    "connector_disconnected",
    "connector_credential_invalid",
    "connector_credential_unavailable",
}


class GitHubBuildSourceProvider(BuildSourceProvider):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        github: GitHubSourceProvider,
    ) -> None:
        self._sessions = sessions
        self._github = github

    async def source_archive(self, build: Build) -> GitHubSourceArchive:
        try:
            async with self._sessions() as session, session.begin():
                repository = SQLAlchemySourceControlQueries(session)
                access = await get_repository_provider_access(
                    repository,
                    project_id=build.project_id,
                    repository_id=build.repository_id,
                )
        except HubApplicationError as error:
            raise BuildSourceFailure(
                "source_access_unavailable",
                retryable=error.code not in _NON_RETRYABLE_SOURCE_ERRORS,
            ) from error

        try:
            archive = await self._github.get_source_archive(
                GitHubInstallation(access.installation.installation_id),
                access.slug,
                build.source_revision,
            )
        except HubApplicationError as error:
            raise BuildSourceFailure(
                "source_provider_unavailable",
                retryable=error.kind in {"unavailable", "upstream_failure"},
            ) from error
        if archive.source_revision != build.source_revision:
            raise BuildSourceFailure("source_revision_mismatch", retryable=False)
        return archive
