"""Read preview cleanup inputs and provider authorization for Worker inspection."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    SourceControlConnectionRepository,
)
from hub.domain.environments.instance import EnvironmentInstance
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository
from ownlayer_contracts.preview_cleanup import (
    PreviewCleanupCandidateContext,
    PreviewCleanupCandidates,
    PreviewCleanupCandidatesRequest,
    PullRequestPreviewCleanupCandidates,
    PullRequestPreviewCleanupRequest,
)


class GetPreviewCleanupCandidatesCommand(BaseModel, Command[PreviewCleanupCandidates]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.preview_cleanup.context", mode="internal"
    )
    request: PreviewCleanupCandidatesRequest


class GetPullRequestPreviewCleanupCandidatesCommand(
    BaseModel, Command[PullRequestPreviewCleanupCandidates]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.preview_cleanup.pull_request_context", mode="internal"
    )
    request: PullRequestPreviewCleanupRequest


@command_handler(GetPreviewCleanupCandidatesCommand)
class GetPreviewCleanupCandidatesHandler:
    def __init__(
        self,
        instances: EnvironmentInstanceRepository,
        repositories: ConnectedRepositoryStore,
        connections: SourceControlConnectionRepository,
    ) -> None:
        self._instances = instances
        self._repositories = repositories
        self._connections = connections

    async def execute(
        self, command: GetPreviewCleanupCandidatesCommand
    ) -> PreviewCleanupCandidates:
        request = command.request
        instances = await self._instances.preview_instances(
            after=request.after, limit=request.limit
        )
        contexts: list[PreviewCleanupCandidateContext] = []
        for instance in instances:
            repository = (
                None
                if instance.source_repository_id is None
                else await self._repositories.get_repository_state(
                    project_id=instance.project_id,
                    repository_id=instance.source_repository_id,
                )
            )
            contexts.append(await _candidate_context(self._connections, instance, repository))
        return PreviewCleanupCandidates(items=tuple(contexts))


@command_handler(GetPullRequestPreviewCleanupCandidatesCommand)
class GetPullRequestPreviewCleanupCandidatesHandler:
    def __init__(
        self,
        instances: EnvironmentInstanceRepository,
        repositories: ConnectedRepositoryStore,
    ) -> None:
        self._instances = instances
        self._repositories = repositories

    async def execute(
        self, command: GetPullRequestPreviewCleanupCandidatesCommand
    ) -> PullRequestPreviewCleanupCandidates:
        request = command.request
        contexts: list[PreviewCleanupCandidateContext] = []
        repositories = await self._repositories.find_repositories_by_provider_id(
            provider_repository_id=request.provider_repository_id
        )
        for repository in repositories:
            instances = await self._instances.preview_instances_for_pull_request(
                project_id=repository.project_id,
                repository_id=repository.id,
                pull_request_number=request.pull_request_number,
            )
            contexts.extend(
                PreviewCleanupCandidateContext(
                    environment_id=instance.id,
                    project_id=instance.project_id,
                    pull_request_number=instance.pull_request_number,
                )
                for instance in instances
            )
        return PullRequestPreviewCleanupCandidates(items=tuple(contexts))


async def _candidate_context(
    connections: SourceControlConnectionRepository,
    instance: EnvironmentInstance,
    repository: ConnectedRepository | None,
) -> PreviewCleanupCandidateContext:
    installation_id = None
    repository_slug = None
    if repository is not None and repository.provider is SourceControlProvider.GITHUB:
        connection = await connections.get_source_control_connection(
            project_id=instance.project_id,
            connector_id=repository.connection_id,
        )
        if (
            repository.connected
            and connection is not None
            and connection.connected
            and connection.installation_id is not None
        ):
            installation_id = connection.installation_id
            repository_slug = repository.slug.value
    return PreviewCleanupCandidateContext(
        environment_id=instance.id,
        project_id=instance.project_id,
        pull_request_number=instance.pull_request_number,
        repository_slug=repository_slug,
        installation_id=installation_id,
    )
