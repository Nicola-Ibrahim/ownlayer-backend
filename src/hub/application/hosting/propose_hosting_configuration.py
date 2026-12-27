"""Publish the selected blueprint as a customer-reviewed GitHub pull request."""

import hashlib
from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.delivery import GitHubPullRequest
from hub.application.interfaces.onboarding import (
    HostingAccess,
    HostingConfigurationRenderer,
)
from hub.application.interfaces.source_control import (
    GitHubConfigurationProvider,
    GitHubRepositoryAccess,
    SourceArchiveContent,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.hosting.blueprint import HostingBlueprint
from hub.domain.hosting.onboarding import (
    ProjectOnboarding,
    ProjectOnboardingStage,
)
from hub.domain.projects.project import Project
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository
from hub.domain.source_control.source_preparation import SourceInspection, SourcePreparationStatus
from shared.mediator import AuthorizationMetadata, Command, command_handler


class ProposeHostingConfigurationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    stage: ProjectOnboardingStage
    revision: int
    pull_request_number: int
    branch: str
    pull_request_url: str
    head_commit_sha: str


class ProposeHostingConfigurationCommand(BaseModel, Command[ProposeHostingConfigurationResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.configuration.publish", resource="project_onboarding"
    )

    project_id: UUID


@dataclass(frozen=True, slots=True)
class _ConfigurationPublication:
    onboarding_revision: int
    service_configuration_revision: int
    branch: str
    pull_request: GitHubPullRequest


@command_handler(ProposeHostingConfigurationCommand, external_io=True)
class ProposeHostingConfigurationHandler:
    def __init__(
        self,
        hosting: HostingAccess,
        repository_access: GitHubRepositoryAccess,
        github: GitHubConfigurationProvider,
        renderer: HostingConfigurationRenderer,
    ) -> None:
        self._hosting = hosting
        self._repository_access = repository_access
        self._github = github
        self._renderer = renderer

    async def execute(
        self, command: ProposeHostingConfigurationCommand
    ) -> ProposeHostingConfigurationResult:
        onboarding, project, service, repository, source_inspection = await self._load_selection(
            command.project_id
        )
        if onboarding.blueprint is None or onboarding.parameters is None:
            raise self._blueprint_required()
        if repository.provider is not SourceControlProvider.GITHUB:
            raise HubApplicationError(
                "github_repository_required",
                "The selected hosting blueprint currently requires a GitHub repository",
                kind="invalid",
            )
        files = self._render_files(service, onboarding, source_inspection)
        branch = _configuration_branch(files, onboarding.blueprint)
        if (
            onboarding.stage is ProjectOnboardingStage.CONFIGURATION_PROPOSED
            and onboarding.configuration_branch != branch
        ):
            raise HubApplicationError(
                "configuration_proposal_pending",
                "The service configuration changed while a pull request is pending",
                kind="conflict",
            )
        access = await self._repository_access.get_repository_provider_access(
            project_id=project.id,
            repository_id=repository.id,
        )
        title = f"Ownlayer: Add {service.specification.service_name} hosting configuration"
        body = (
            f"Ownlayer proposes the reviewed {onboarding.blueprint.id} "
            f"blueprint version {onboarding.blueprint.version}.\n\n"
            "Review every proposed addition and modification before merging to continue "
            "onboarding. No credentials are included."
        )

        pull_request = await self._github.create_configuration_pull_request(
            access.installation,
            repository=access.slug,
            default_branch=repository.default_branch,
            branch=branch,
            title=title,
            body=body,
            files=files,
        )
        if pull_request.head_branch != branch:
            raise HubApplicationError(
                "provider_repository_mismatch",
                "GitHub returned a pull request for a different configuration branch",
                kind="conflict",
            )
        return await self._persist(
            command,
            _ConfigurationPublication(
                onboarding_revision=onboarding.revision,
                service_configuration_revision=service.configuration_revision,
                branch=branch,
                pull_request=pull_request,
            ),
        )

    async def _persist(
        self,
        command: ProposeHostingConfigurationCommand,
        publication: _ConfigurationPublication,
    ) -> ProposeHostingConfigurationResult:
        onboarding = await self._hosting.get_onboarding(command.project_id)
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        if onboarding.revision != publication.onboarding_revision:
            raise HubApplicationError(
                "project_onboarding_conflict",
                "Project onboarding changed while configuration was published",
                kind="conflict",
            )
        service_id = onboarding.parameters.service_id if onboarding.parameters is not None else None
        service = (
            None
            if service_id is None
            else await self._hosting.get_service(
                project_id=command.project_id, service_id=service_id
            )
        )
        source_preparation = (
            None
            if onboarding.source_preparation_id is None
            else await self._hosting.get_source_preparation(
                project_id=command.project_id,
                preparation_id=onboarding.source_preparation_id,
            )
        )
        source_inspection = None if source_preparation is None else source_preparation.result
        if (
            service is None
            or service.configuration_revision != publication.service_configuration_revision
            or onboarding.blueprint is None
            or onboarding.parameters is None
            or source_preparation is None
            or source_preparation.status is not SourcePreparationStatus.SUCCEEDED
            or source_inspection is None
            or source_inspection.source_revision.commit_sha != onboarding.source_commit_sha
            or _configuration_branch(
                self._render_files(service, onboarding, source_inspection), onboarding.blueprint
            )
            != publication.branch
            or publication.pull_request.head_branch != publication.branch
        ):
            raise HubApplicationError(
                "project_configuration_conflict",
                "Service configuration changed while the pull request was published",
                kind="conflict",
            )
        pull_request = publication.pull_request
        try:
            updated = onboarding.propose_configuration(
                pull_request_number=pull_request.number,
                branch=publication.branch,
                pull_request_url=pull_request.web_url,
                head_commit_sha=pull_request.head_commit_sha,
            )
        except DomainError as error:
            raise HubApplicationError(
                "configuration_proposal_conflict",
                "A different configuration proposal is already recorded",
                kind="conflict",
            ) from error
        if updated != onboarding and not await self._hosting.save_onboarding(
            updated, expected_revision=onboarding.revision
        ):
            raise HubApplicationError(
                "project_onboarding_conflict",
                "Project onboarding changed concurrently",
                kind="conflict",
            )
        return ProposeHostingConfigurationResult(
            project_id=updated.project_id,
            stage=updated.stage,
            revision=updated.revision,
            pull_request_number=pull_request.number,
            branch=publication.branch,
            pull_request_url=pull_request.web_url,
            head_commit_sha=pull_request.head_commit_sha,
        )

    async def _load_selection(
        self, project_id: UUID
    ) -> tuple[ProjectOnboarding, Project, Service, ConnectedRepository, SourceInspection]:
        onboarding = await self._hosting.get_onboarding(project_id)
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        if onboarding.parameters is None:
            raise self._blueprint_required()
        project = await self._hosting.get_project(project_id)
        if project is None:
            raise HubApplicationError("project_not_found", "Project not found", kind="not_found")
        service = await self._hosting.get_service(
            project_id=project.id, service_id=onboarding.parameters.service_id
        )
        if service is None:
            raise HubApplicationError("service_not_found", "Service not found", kind="not_found")
        repository = await self._hosting.get_repository(
            project_id=project.id, repository_id=service.source_repository_id
        )
        if repository is None or not repository.connected:
            raise HubApplicationError(
                "repository_not_found",
                "Connected service repository was not found",
                kind="not_found",
            )
        source_preparation = (
            None
            if onboarding.source_preparation_id is None
            else await self._hosting.get_source_preparation(
                project_id=project_id, preparation_id=onboarding.source_preparation_id
            )
        )
        source_inspection = None if source_preparation is None else source_preparation.result
        if (
            source_preparation is None
            or source_preparation.status is not SourcePreparationStatus.SUCCEEDED
            or source_preparation.repository_id != service.source_repository_id
            or source_inspection is None
            or source_inspection.source_revision.commit_sha != onboarding.source_commit_sha
        ):
            raise HubApplicationError(
                "source_preparation_required",
                "The selected source inspection is unavailable. Run source preparation again "
                "before publishing configuration.",
                kind="conflict",
            )
        return onboarding, project, service, repository, source_inspection

    def _render_files(
        self,
        service: Service,
        onboarding: ProjectOnboarding,
        source_inspection: SourceInspection,
    ) -> tuple[SourceArchiveContent, ...]:
        if onboarding.blueprint is None or onboarding.parameters is None:
            raise self._blueprint_required()
        return tuple(
            SourceArchiveContent(path=item.path, content=item.content.encode("utf-8"))
            for item in self._renderer.render(
                blueprint=onboarding.blueprint,
                service=service,
                parameters=onboarding.parameters,
                source_inspection=source_inspection,
            )
        )

    @staticmethod
    def _blueprint_required() -> HubApplicationError:
        return HubApplicationError(
            "hosting_blueprint_required",
            "Select a hosting blueprint before publishing configuration",
            kind="invalid",
        )


def _configuration_branch(
    files: tuple[SourceArchiveContent, ...], blueprint: HostingBlueprint
) -> str:
    digest = hashlib.sha256()
    for item in sorted(files, key=lambda source_file: source_file.path):
        digest.update(item.path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(item.content)
        digest.update(b"\0")
    brand = "ownlayer" if blueprint.version == "1.2.0" else "developers-hub"
    return f"{brand}/config-{digest.hexdigest()[:24]}"
