"""Publish approved hosting configuration and report the provider observation."""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID

from ownlayer_contracts.hosting import (
    HostingConfigurationPublicationResultMessage,
    HostingExecutionContextRequest,
    hosting_configuration_publication_result,
    publish_hosting_configuration,
)
from worker.errors import WorkerFailure
from worker.jobs.hosting.common import _error_code, _operation_error
from worker.jobs.hosting.contracts import (
    HostingConfigurationRenderer,
    HostingExecutionContextReader,
)
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import GitHubInstallation, SourceArchiveContent
from worker.providers.github.contracts import GitHubConfigurationPublisher


class PublishHostingConfigurationJob:
    def __init__(
        self,
        context: HostingExecutionContextReader,
        github: GitHubConfigurationPublisher,
        renderer: HostingConfigurationRenderer,
        recovery: OutboxRecovery,
    ) -> None:
        self._context = context
        self._github = github
        self._renderer = renderer
        self._recovery = recovery

    async def execute(self, project_id: UUID, revision: int) -> bool:
        request = HostingExecutionContextRequest(project_id=project_id, revision=revision)
        try:
            context = await self._context.load_configuration_publication(request)
            files = tuple(
                SourceArchiveContent(path=item.path, content=item.content.encode("utf-8"))
                for item in self._renderer.render(context)
            )
            branch = _configuration_branch(files, context.blueprint_version)
            pull_request = await self._github.create_configuration_pull_request(
                GitHubInstallation(context.installation_id),
                repository=context.repository_slug,
                default_branch=context.default_branch,
                branch=branch,
                title=(
                    "Ownlayer: Add "
                    f"{context.service.specification.service_name} hosting configuration"
                ),
                body=(
                    f"Ownlayer proposes the reviewed {context.blueprint_id} blueprint "
                    f"version {context.blueprint_version}.\n\nReview every proposed addition "
                    "and modification before merging to continue onboarding. "
                    "No credentials are included."
                ),
                files=files,
            )
            if pull_request.head_branch != branch:
                raise _operation_error(
                    "provider_repository_mismatch",
                    "GitHub returned an unexpected pull request",
                    "conflict",
                )
            result = HostingConfigurationPublicationResultMessage(
                project_id=project_id,
                revision=revision,
                outcome="succeeded",
                occurred_at=datetime.now(UTC),
                pull_request_number=pull_request.number,
                branch=branch,
                pull_request_url=pull_request.web_url,
                head_commit_sha=pull_request.head_commit_sha,
            )
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._recovery.rearm(
                    (publish_hosting_configuration(project_id, revision),),
                    cooldown=timedelta(seconds=30),
                )
                return False
            result = HostingConfigurationPublicationResultMessage(
                project_id=project_id,
                revision=revision,
                outcome="failed",
                occurred_at=datetime.now(UTC),
                error_code=_error_code(error.code),
            )
        await self._recovery.enqueue((hosting_configuration_publication_result(result),))
        return result.outcome == "succeeded"


def _configuration_branch(files: tuple[SourceArchiveContent, ...], blueprint_version: str) -> str:
    digest = hashlib.sha256()
    for item in sorted(files, key=lambda source_file: source_file.path):
        digest.update(item.path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(item.content)
        digest.update(b"\0")
    brand = "ownlayer" if blueprint_version == "1.2.0" else "developers-hub"
    return f"{brand}/config-{digest.hexdigest()[:24]}"
