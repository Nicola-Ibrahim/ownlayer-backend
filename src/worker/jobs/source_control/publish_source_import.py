"""Publish an approved source archive to a private GitHub repository."""

import asyncio
from typing import cast
from uuid import NAMESPACE_URL, UUID, uuid5

from dishka import AsyncContainer

from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    SourceArchiveInspector,
    SourceControlConnectionRepository,
    SourceImportRepository,
)
from hub.application.messages.source_control import (
    SourceImportRequested,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.repository_association import associate_repository
from hub.application.source_control.source.publish_source_import import select_source_import_paths
from hub.domain.source_control.connection import SourceControlConnection
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus
from shared.infra.action import execute_in_action
from worker.jobs.source_control.common import rearm, safe_error_code, same_connection
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import (
    GitHubRepositoryPublisher,
    GitHubWriteAuthorization,
    SourceArchiveContent,
)


class PublishSourceImportJob:
    def __init__(
        self,
        container: AsyncContainer,
        github: GitHubRepositoryPublisher,
        authorization: GitHubWriteAuthorization,
        inspector: SourceArchiveInspector,
    ) -> None:
        self._container = container
        self._github = github
        self._authorization = authorization
        self._inspector = inspector

    async def execute(self, import_id: UUID) -> bool:
        async def load(
            action: AsyncContainer,
        ) -> tuple[SourceImport, bytes, SourceControlConnection | None] | None:
            imports = await action.get(SourceImportRepository)
            loaded = await imports.get_with_archive(import_id)
            if loaded is None or loaded[0].status is not SourceImportStatus.PENDING:
                return None
            source_import, archive = loaded
            connections = await action.get(SourceControlConnectionRepository)
            connection = await connections.get_source_control_connection(
                project_id=source_import.project_id, connector_id=source_import.connector_id
            )
            return source_import, archive, connection

        context = await execute_in_action(self._container, load)
        if context is None:
            return False
        source_import, archive, connection = context
        if not same_connection(source_import, connection):
            await self._fail_import(source_import, "connector_disconnected")
            return False
        assert connection is not None
        try:
            inspection = await asyncio.to_thread(self._inspector.inspect, archive)
            if inspection.sha256 != source_import.archive_sha256:
                raise HubApplicationError(
                    "source_archive_changed",
                    "Staged source archive digest changed",
                    kind="conflict",
                )
            paths = select_source_import_paths(
                inspection,
                source_import.exclude_paths,
                source_import.approved_warning_paths,
            )
            inspected_files = await asyncio.to_thread(self._inspector.read_files, archive, paths)
            files = tuple(
                SourceArchiveContent(
                    path=item.path,
                    content=item.content,
                    executable=item.executable,
                )
                for item in inspected_files
            )
            repository = await self._github.import_private_repository(
                GitHubInstallation(source_import.installation_id),
                account=source_import.account_login,
                name=source_import.repository_name,
                description=source_import.description,
                import_id=source_import.id,
                archive_sha256=source_import.archive_sha256,
                files=files,
            )
            if (
                not repository.private
                or repository.slug.partition("/")[0].casefold()
                != source_import.account_login.casefold()
            ):
                raise HubApplicationError(
                    "provider_repository_mismatch",
                    "GitHub returned an unexpected repository",
                    kind="conflict",
                )
            if not await self._authorization.has_repository_write_access(
                GitHubInstallation(source_import.installation_id),
                repository.slug,
                source_import.github_user_id,
                source_import.github_user_login,
            ):
                raise HubApplicationError(
                    "github_repository_access_denied",
                    "The GitHub user who authorized this connection cannot write "
                    "to this repository",
                    kind="forbidden",
                )
        except HubApplicationError as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await rearm(self._container, SourceImportRequested(source_import.id))
                return False
            await self._fail_import(source_import, safe_error_code(error.code))
            return False

        candidate = connection.connect_repository(
            repository_id=uuid5(
                NAMESPACE_URL, f"developers-hub:source-import-repository:{source_import.id}"
            ),
            provider_repository_id=repository.provider_repository_id,
            slug=repository.slug,
            web_url=repository.web_url,
            default_branch=repository.default_branch,
        )

        async def persist(action: AsyncContainer) -> bool:
            imports = await action.get(SourceImportRepository)
            current = await imports.get(source_import.id)
            if current is None or current.status is not SourceImportStatus.PENDING:
                return False
            connections = await action.get(SourceControlConnectionRepository)
            repositories = await action.get(ConnectedRepositoryStore)
            fresh_connection = await connections.get_source_control_connection(
                project_id=current.project_id, connector_id=current.connector_id, for_update=True
            )
            if not same_connection(current, fresh_connection):
                return cast(
                    bool,
                    await imports.save(
                        current.fail(error_code="connector_disconnected"),
                        expected=current.status,
                    ),
                )
            associated = await associate_repository(
                connections,
                repositories,
                candidate,
                allow_existing=True,
                conflict_message="Imported repository could not be connected to this project",
            )
            completed = current.succeed(
                repository_id=associated.id,
                provider_repository_id=repository.provider_repository_id,
                slug=repository.slug,
                web_url=repository.web_url,
                default_branch=repository.default_branch,
            )
            return cast(bool, await imports.save(completed, expected=current.status))

        return await execute_in_action(self._container, persist)

    async def _fail_import(self, source_import: SourceImport, error_code: str) -> None:
        async def persist(action: AsyncContainer) -> None:
            imports = await action.get(SourceImportRepository)
            current = await imports.get(source_import.id)
            if current is not None and current.status is SourceImportStatus.PENDING:
                await imports.save(current.fail(error_code=error_code), expected=current.status)

        await execute_in_action(self._container, persist)
