"""Publish the approved hosting configuration."""

import hashlib
from dataclasses import dataclass
from typing import cast
from uuid import UUID

from dishka import AsyncContainer

from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    SourceControlConnectionRepository,
)
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.messages.hosting import (
    HostingConfigurationPublicationRequested,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository
from hub.domain.source_control.source_preparation import SourceInspection, SourcePreparationStatus
from shared.infra.action import execute_in_action
from worker.jobs.hosting.common import _error_code, _operation_error, _rearm
from worker.jobs.hosting.contracts import HostingConfigurationRenderer
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubConfigurationPublisher, SourceArchiveContent


@dataclass(frozen=True, slots=True)
class _ConfigurationContext:
    onboarding: ProjectOnboarding
    service: Service
    repository: ConnectedRepository
    connection: SourceControlConnection


class PublishHostingConfigurationJob:
    def __init__(
        self,
        container: AsyncContainer,
        github: GitHubConfigurationPublisher,
        renderer: HostingConfigurationRenderer,
    ) -> None:
        self._container = container
        self._github = github
        self._renderer = renderer

    async def execute(self, project_id: UUID, revision: int) -> bool:
        async def load(
            action: AsyncContainer,
        ) -> tuple[_ConfigurationContext, SourceInspection] | None:
            onboardings = await action.get(ProjectOnboardingRepository)
            onboarding = await onboardings.get(project_id=project_id)
            if (
                onboarding is None
                or onboarding.stage is not ProjectOnboardingStage.CONFIGURATION_PUBLISHING
                or onboarding.revision != revision
                or onboarding.parameters is None
                or onboarding.blueprint is None
            ):
                return None
            projects = await action.get(ProjectRepository)
            services = await action.get(ServiceRepository)
            repositories = await action.get(ConnectedRepositoryStore)
            preparations = await action.get(SourcePreparationRepository)
            connections = await action.get(SourceControlConnectionRepository)
            project = await projects.get(project_id)
            if project is None:
                raise _operation_error("project_not_found", "Project was not found", "not_found")
            service = await services.get(
                project_id=project_id, service_id=onboarding.parameters.service_id
            )
            if service is None:
                raise _operation_error("service_not_found", "Service was not found", "not_found")
            if (
                onboarding.parameters.service_configuration_revision is None
                or service.configuration_revision
                != onboarding.parameters.service_configuration_revision
            ):
                raise _operation_error(
                    "service_configuration_changed",
                    "Service configuration changed after the hosting blueprint was selected",
                    "conflict",
                )
            repository = await repositories.get_repository_state(
                project_id=project_id, repository_id=service.source_repository_id
            )
            if repository is None or not repository.connected:
                raise _operation_error(
                    "repository_not_found", "Connected repository was not found", "not_found"
                )
            preparation = (
                None
                if onboarding.source_preparation_id is None
                else await preparations.get(
                    project_id=project_id, preparation_id=onboarding.source_preparation_id
                )
            )
            if (
                repository.provider is not SourceControlProvider.GITHUB
                or preparation is None
                or preparation.status is not SourcePreparationStatus.SUCCEEDED
                or preparation.result is None
                or preparation.result.source_revision.commit_sha != onboarding.source_commit_sha
            ):
                raise _operation_error(
                    "source_preparation_required",
                    "The accepted source inspection is no longer available",
                    "conflict",
                )
            connection = await connections.get_source_control_connection(
                project_id=project_id, connector_id=repository.connection_id
            )
            if connection is None or not connection.connected or connection.installation_id is None:
                raise _operation_error(
                    "connector_disconnected", "GitHub is disconnected", "conflict"
                )
            return _ConfigurationContext(
                onboarding, service, repository, connection
            ), preparation.result

        try:
            loaded = await execute_in_action(self._container, load)
            if loaded is None:
                return False
            context, source_inspection = loaded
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
        except HubApplicationError as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await _rearm(
                    self._container,
                    HostingConfigurationPublicationRequested(project_id, revision),
                )
                return False
            await self._fail_publication(project_id, revision, _error_code(error.code))
            return False

        async def persist(action: AsyncContainer) -> bool:
            onboardings = await action.get(ProjectOnboardingRepository)
            current = await onboardings.get_for_update(project_id=project_id)
            if (
                current is None
                or current.stage is not ProjectOnboardingStage.CONFIGURATION_PUBLISHING
                or current.revision != revision
            ):
                return False
            completed = current.propose_configuration(
                pull_request_number=pull_request.number,
                branch=branch,
                pull_request_url=pull_request.web_url,
                head_commit_sha=pull_request.head_commit_sha,
            )
            return cast(bool, await onboardings.save(completed, expected_revision=current.revision))

        return await execute_in_action(self._container, persist)

    async def _fail_publication(self, project_id: UUID, revision: int, code: str) -> None:
        async def fail(action: AsyncContainer) -> None:
            onboardings = await action.get(ProjectOnboardingRepository)
            current = await onboardings.get_for_update(project_id=project_id)
            if (
                current is not None
                and current.stage is ProjectOnboardingStage.CONFIGURATION_PUBLISHING
                and current.revision == revision
            ):
                await onboardings.save(
                    current.fail_configuration_publication(error_code=code),
                    expected_revision=revision,
                )

        await execute_in_action(self._container, fail)


def _configuration_branch(files: tuple[SourceArchiveContent, ...], blueprint_version: str) -> str:
    digest = hashlib.sha256()
    for item in sorted(files, key=lambda source_file: source_file.path):
        digest.update(item.path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(item.content)
        digest.update(b"\0")
    brand = "ownlayer" if blueprint_version == "1.2.0" else "developers-hub"
    return f"{brand}/config-{digest.hexdigest()[:24]}"
