"""Accept durable publication of the selected hosting configuration."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import ConnectedRepositoryStore
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.source_preparation import SourcePreparationStatus
from ownlayer_contracts.hosting import (
    publish_hosting_configuration,
)


class ProposeHostingConfigurationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    stage: ProjectOnboardingStage
    revision: int
    pull_request_number: int | None = None
    branch: str | None = None
    pull_request_url: str | None = None
    head_commit_sha: str | None = None


class ProposeHostingConfigurationCommand(BaseModel, Command[ProposeHostingConfigurationResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.configuration.publish", resource="project_onboarding"
    )

    project_id: UUID


@command_handler(ProposeHostingConfigurationCommand)
class ProposeHostingConfigurationHandler:
    def __init__(
        self,
        onboardings: ProjectOnboardingRepository,
        projects: ProjectRepository,
        services: ServiceRepository,
        repositories: ConnectedRepositoryStore,
        preparations: SourcePreparationRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._onboardings = onboardings
        self._projects = projects
        self._services = services
        self._repositories = repositories
        self._preparations = preparations
        self._outbox = outbox

    async def execute(
        self, command: ProposeHostingConfigurationCommand
    ) -> ProposeHostingConfigurationResult:
        onboarding = await self._onboardings.get_for_update(project_id=command.project_id)
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        if onboarding.stage is ProjectOnboardingStage.CONFIGURATION_PROPOSED:
            return ProposeHostingConfigurationResult(
                project_id=onboarding.project_id,
                stage=onboarding.stage,
                revision=onboarding.revision,
                pull_request_number=onboarding.configuration_pull_request_number,
                branch=onboarding.configuration_branch,
                pull_request_url=onboarding.configuration_pull_request_url,
                head_commit_sha=onboarding.configuration_head_commit_sha,
            )
        if onboarding.stage is ProjectOnboardingStage.CONFIGURATION_PUBLISHING:
            await self._outbox.schedule(
                publish_hosting_configuration(command.project_id, onboarding.revision)
            )
            return ProposeHostingConfigurationResult(
                project_id=onboarding.project_id,
                stage=onboarding.stage,
                revision=onboarding.revision,
                pull_request_number=onboarding.configuration_pull_request_number,
                branch=onboarding.configuration_branch,
                pull_request_url=onboarding.configuration_pull_request_url,
                head_commit_sha=onboarding.configuration_head_commit_sha,
            )
        if onboarding.parameters is None or onboarding.blueprint is None:
            raise HubApplicationError(
                "hosting_blueprint_required",
                "Select and validate a hosting blueprint before publishing configuration",
                kind="conflict",
            )
        project = await self._projects.get(command.project_id)
        if project is None:
            raise HubApplicationError(
                "project_not_found", "Project was not found", kind="not_found"
            )
        service = await self._services.get(
            project_id=project.id, service_id=onboarding.parameters.service_id
        )
        if service is None:
            raise HubApplicationError(
                "service_not_found", "Service was not found", kind="not_found"
            )
        if (
            onboarding.parameters.service_configuration_revision is None
            or service.configuration_revision
            != onboarding.parameters.service_configuration_revision
        ):
            raise HubApplicationError(
                "service_configuration_changed",
                "Service configuration changed after the hosting blueprint was selected",
                kind="conflict",
            )
        repository = await self._repositories.get_repository_state(
            project_id=project.id, repository_id=service.source_repository_id
        )
        if repository is None or not repository.connected:
            raise HubApplicationError(
                "repository_not_found",
                "Connected service repository was not found",
                kind="not_found",
            )
        if repository.provider is not SourceControlProvider.GITHUB:
            raise HubApplicationError(
                "github_repository_required",
                "The selected hosting blueprint currently requires a GitHub repository",
                kind="invalid",
            )
        preparation = (
            None
            if onboarding.source_preparation_id is None
            else await self._preparations.get(
                project_id=project.id, preparation_id=onboarding.source_preparation_id
            )
        )
        if (
            preparation is None
            or preparation.repository_id != repository.id
            or preparation.status is not SourcePreparationStatus.SUCCEEDED
            or preparation.result is None
            or preparation.result.source_revision.commit_sha != onboarding.source_commit_sha
        ):
            raise HubApplicationError(
                "source_preparation_required",
                "The selected source inspection is unavailable. Run source preparation again "
                "before publishing configuration.",
                kind="conflict",
            )
        try:
            publishing = onboarding.begin_configuration_publication()
        except DomainError as error:
            raise HubApplicationError(
                "configuration_publication_conflict",
                "Configuration cannot be published at this onboarding stage",
                kind="conflict",
            ) from error
        if publishing is not onboarding and not await self._onboardings.save(
            publishing, expected_revision=onboarding.revision
        ):
            raise HubApplicationError(
                "project_onboarding_conflict",
                "Project onboarding changed concurrently",
                kind="conflict",
            )
        await self._outbox.schedule(
            publish_hosting_configuration(command.project_id, publishing.revision)
        )
        return ProposeHostingConfigurationResult(
            project_id=publishing.project_id,
            stage=publishing.stage,
            revision=publishing.revision,
            pull_request_number=publishing.configuration_pull_request_number,
            branch=publishing.configuration_branch,
            pull_request_url=publishing.configuration_pull_request_url,
            head_commit_sha=publishing.configuration_head_commit_sha,
        )
