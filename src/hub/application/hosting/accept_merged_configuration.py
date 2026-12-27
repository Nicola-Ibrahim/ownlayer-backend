"""Advance onboarding only after GitHub confirms review and merge of its PR."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.delivery import GitHubPullRequestReviewStatus
from hub.application.interfaces.onboarding import HostingAccess
from hub.application.interfaces.source_control import (
    GitHubRepositoryAccess,
    GitHubRepositoryReader,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import (
    ProjectOnboardingStage,
)
from hub.domain.source_control.connection import SourceControlProvider
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, command_handler


class AcceptMergedConfigurationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    stage: ProjectOnboardingStage
    revision: int
    pull_request_number: int
    accepted_head_commit_sha: str
    pull_request_url: str


class AcceptMergedConfigurationCommand(BaseModel, Command[AcceptMergedConfigurationResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.configuration.accept", resource="project_onboarding"
    )

    project_id: UUID


@command_handler(AcceptMergedConfigurationCommand, external_io=True)
class AcceptMergedConfigurationHandler:
    def __init__(
        self,
        hosting: HostingAccess,
        repository_access: GitHubRepositoryAccess,
        github: GitHubRepositoryReader,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._hosting = hosting
        self._repository_access = repository_access
        self._github = github
        self._principal = principal

    async def execute(
        self, command: AcceptMergedConfigurationCommand
    ) -> AcceptMergedConfigurationResult:
        context = await self._hosting.get_configuration_context(command.project_id)
        onboarding = context.onboarding
        if (
            onboarding is None
            or onboarding.stage
            not in {
                ProjectOnboardingStage.CONFIGURATION_PROPOSED,
                ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
                ProjectOnboardingStage.DELIVERY_CONFIGURED,
            }
            or onboarding.parameters is None
            or onboarding.configuration_pull_request_number is None
            or onboarding.configuration_branch is None
            or onboarding.configuration_pull_request_url is None
        ):
            raise self._proposal_not_found()
        service = context.service
        if service is None:
            raise HubApplicationError("service_not_found", "Service not found", kind="not_found")
        repository = context.repository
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
        access = await self._repository_access.get_repository_provider_access(
            project_id=command.project_id,
            repository_id=repository.id,
        )
        status = await self._github.get_pull_request_review_status(
            access.installation, access.slug, onboarding.configuration_pull_request_number
        )
        return await self._accept(command, onboarding.revision, status)

    async def _accept(
        self,
        command: AcceptMergedConfigurationCommand,
        onboarding_revision: int,
        status: GitHubPullRequestReviewStatus,
    ) -> AcceptMergedConfigurationResult:
        onboarding = (await self._hosting.get_configuration_context(command.project_id)).onboarding
        if onboarding is None:
            raise self._proposal_not_found()
        if onboarding.revision != onboarding_revision:
            raise HubApplicationError(
                "project_onboarding_conflict",
                "Project onboarding changed while configuration acceptance was verified",
                kind="conflict",
            )
        if (
            onboarding.configuration_pull_request_number != status.number
            or onboarding.configuration_branch != status.head_branch
            or onboarding.configuration_pull_request_url != status.web_url
        ):
            raise HubApplicationError(
                "configuration_pull_request_mismatch",
                "GitHub returned a different configuration pull request",
                kind="conflict",
            )
        if status.state != "closed" or not status.merged or status.approved_review_count < 1:
            raise HubApplicationError(
                "configuration_approval_required",
                "Configuration must have an approval for its current head and be merged",
                kind="conflict",
            )
        try:
            updated = onboarding.accept_merged_configuration(
                pull_request_number=status.number,
                branch=status.head_branch,
                head_commit_sha=status.head_commit_sha,
                merged=status.merged,
                approved_review_count=status.approved_review_count,
            )
        except DomainError as error:
            raise HubApplicationError(
                "configuration_approval_required",
                "Configuration must have an approval for its current head and be merged",
                kind="conflict",
            ) from error
        if updated != onboarding and not await self._hosting.save_onboarding(
            updated,
            expected_revision=onboarding.revision,
            principal=self._principal,
            operation=command,
        ):
            raise HubApplicationError(
                "project_onboarding_conflict",
                "Project onboarding changed concurrently",
                kind="conflict",
            )
        return AcceptMergedConfigurationResult(
            project_id=updated.project_id,
            stage=updated.stage,
            revision=updated.revision,
            pull_request_number=status.number,
            accepted_head_commit_sha=status.head_commit_sha,
            pull_request_url=updated.configuration_pull_request_url or status.web_url,
        )

    @staticmethod
    def _proposal_not_found() -> HubApplicationError:
        return HubApplicationError(
            "configuration_proposal_not_found",
            "Configuration pull request was not found",
            kind="not_found",
        )
