"""Publish the approved hosting configuration."""

import hashlib
from datetime import timedelta
from uuid import UUID

from hub.domain.source_control.connection import SourceControlProvider
from shared.contracts.hub.hosting import (
    HostingConfigurationPublicationRequested,
)
from shared.contracts.source_archive import SourceArchiveContent
from worker.errors import WorkerFailure
from worker.jobs.hosting.common import _error_code, _operation_error
from worker.jobs.hosting.contracts import HostingConfigurationRenderer, HostingDeliveryExecution
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubConfigurationPublisher


class PublishHostingConfigurationJob:
    def __init__(
        self,
        execution: HostingDeliveryExecution,
        github: GitHubConfigurationPublisher,
        renderer: HostingConfigurationRenderer,
        recovery: OutboxRecovery,
    ) -> None:
        self._execution = execution
        self._github = github
        self._renderer = renderer
        self._recovery = recovery

    async def execute(self, project_id: UUID, revision: int) -> bool:
        try:
            loaded = await self._execution.load_configuration_publication(
                project_id=project_id, revision=revision
            )
            if loaded is None:
                return False
            context = loaded
            source_inspection = context.source_inspection
            if context.onboarding.parameters is None or context.onboarding.blueprint is None:
                return False
            if (
                context.service.configuration_revision
                != context.onboarding.parameters.service_configuration_revision
            ):
                raise _operation_error(
                    "service_configuration_changed",
                    "Service configuration changed after the hosting blueprint was selected",
                    "conflict",
                )
            if (
                context.repository.provider is not SourceControlProvider.GITHUB
                or not context.repository.connected
                or source_inspection.source_revision.commit_sha
                != context.onboarding.source_commit_sha
            ):
                raise _operation_error(
                    "source_preparation_required",
                    "The accepted source inspection is no longer available",
                    "conflict",
                )
            if not context.connection.connected or context.connection.installation_id is None:
                raise _operation_error(
                    "connector_disconnected", "GitHub is disconnected", "conflict"
                )
            assert context.connection.installation_id is not None
            assert context.onboarding.blueprint is not None
            assert context.onboarding.parameters is not None
            files = tuple(
                SourceArchiveContent(path=item.path, content=item.content.encode("utf-8"))
                for item in self._renderer.render(
                    blueprint=context.onboarding.blueprint,
                    service=context.service,
                    parameters=context.onboarding.parameters,
                    source_inspection=source_inspection,
                )
            )
            branch = _configuration_branch(files, context.onboarding.blueprint.version)
            title = (
                f"Ownlayer: Add {context.service.specification.service_name} hosting configuration"
            )
            body = (
                f"Ownlayer proposes the reviewed {context.onboarding.blueprint.id} blueprint "
                f"version {context.onboarding.blueprint.version}.\n\n"
                "Review every proposed addition and modification before merging to continue "
                "onboarding. No credentials are included."
            )
            pull_request = await self._github.create_configuration_pull_request(
                GitHubInstallation(context.connection.installation_id),
                repository=context.repository.slug.value,
                default_branch=context.repository.default_branch,
                branch=branch,
                title=title,
                body=body,
                files=files,
            )
            if pull_request.head_branch != branch:
                raise _operation_error(
                    "provider_repository_mismatch",
                    "GitHub returned an unexpected pull request",
                    "conflict",
                )
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._recovery.rearm(
                    (HostingConfigurationPublicationRequested(project_id, revision),),
                    cooldown=timedelta(seconds=30),
                )
                return False
            await self._execution.fail_configuration_publication(
                project_id=project_id,
                revision=revision,
                code=_error_code(error.code),
            )
            return False
        return await self._execution.complete_configuration_publication(
            project_id=project_id,
            revision=revision,
            pull_request_number=pull_request.number,
            branch=branch,
            pull_request_url=pull_request.web_url,
            head_commit_sha=pull_request.head_commit_sha,
        )


def _configuration_branch(files: tuple[SourceArchiveContent, ...], blueprint_version: str) -> str:
    digest = hashlib.sha256()
    for item in sorted(files, key=lambda source_file: source_file.path):
        digest.update(item.path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(item.content)
        digest.update(b"\0")
    brand = "ownlayer" if blueprint_version == "1.2.0" else "developers-hub"
    return f"{brand}/config-{digest.hexdigest()[:24]}"
