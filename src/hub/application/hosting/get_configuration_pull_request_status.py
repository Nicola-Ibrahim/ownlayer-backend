"""Read live review and merge progress for the configuration pull request."""

from datetime import datetime
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.delivery import GitHubPullRequestReviewStatus
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubRepositoryReader,
    SourceControlQueries,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.queries import (
    get_repository_provider_access,
)
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.source_control.connection import SourceControlProvider
from shared.mediator import AuthorizationMetadata, Query, query_handler
from shared.mediator.staged import DeferredExecution


class ConfigurationPullRequestStatusResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    onboarding_revision: int
    pull_request_number: int
    state: Literal["open", "closed"]
    merged: bool
    base_branch: str
    head_branch: str
    head_commit_sha: str
    expected_head_commit_sha: str
    current_proposal_revision: bool
    approved_review_count: int
    pull_request_url: str
    updated_at: datetime


class GetConfigurationPullRequestStatusQuery(
    BaseModel, Query[ConfigurationPullRequestStatusResult]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.configuration.status", resource="project_onboarding"
    )

    project_id: UUID


@query_handler(GetConfigurationPullRequestStatusQuery, staged=True)
class GetConfigurationPullRequestStatusHandler:
    def __init__(
        self,
        onboardings: ProjectOnboardingRepository,
        services: ServiceRepository,
        integrations: ConnectedRepositoryRepository,
        source_control_queries: SourceControlQueries,
        github: GitHubRepositoryReader,
    ) -> None:
        self._onboardings = onboardings
        self._services = services
        self._integrations = integrations
        self._source_control_queries = source_control_queries
        self._github = github

    async def prepare(
        self, query: GetConfigurationPullRequestStatusQuery
    ) -> DeferredExecution[ConfigurationPullRequestStatusResult]:
        onboarding = await self._onboardings.get(project_id=query.project_id)
        if (
            onboarding is None
            or onboarding.stage
            not in {
                ProjectOnboardingStage.CONFIGURATION_PROPOSED,
                ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
                ProjectOnboardingStage.DELIVERY_CONFIGURED,
            }
            or onboarding.configuration_pull_request_number is None
            or onboarding.configuration_branch is None
            or onboarding.configuration_pull_request_url is None
            or onboarding.configuration_head_commit_sha is None
            or onboarding.parameters is None
        ):
            raise HubApplicationError(
                "configuration_proposal_not_found",
                "Configuration pull request was not found",
                kind="not_found",
            )
        service = await self._services.get(
            project_id=query.project_id, service_id=onboarding.parameters.service_id
        )
        if service is None:
            raise HubApplicationError("service_not_found", "Service not found", kind="not_found")
        repository = await self._integrations.get_repository_state(
            project_id=query.project_id,
            repository_id=service.source_repository_id,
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
        access = await get_repository_provider_access(
            self._source_control_queries,
            project_id=query.project_id,
            repository_id=repository.id,
        )
        github = self._github
        pull_request_number = onboarding.configuration_pull_request_number
        expected_head = onboarding.configuration_head_commit_sha
        expected_branch = onboarding.configuration_branch
        expected_url = onboarding.configuration_pull_request_url
        onboarding_revision = onboarding.revision

        async def read_status() -> ConfigurationPullRequestStatusResult:
            status: GitHubPullRequestReviewStatus = await github.get_pull_request_review_status(
                access.installation, access.slug, pull_request_number
            )
            if (
                status.number != pull_request_number
                or status.head_branch != expected_branch
                or status.web_url != expected_url
            ):
                raise HubApplicationError(
                    "configuration_pull_request_mismatch",
                    "GitHub returned a different configuration pull request",
                    kind="conflict",
                )
            return ConfigurationPullRequestStatusResult(
                project_id=query.project_id,
                onboarding_revision=onboarding_revision,
                pull_request_number=status.number,
                state=status.state,
                merged=status.merged,
                base_branch=status.base_branch,
                head_branch=status.head_branch,
                head_commit_sha=status.head_commit_sha,
                expected_head_commit_sha=expected_head,
                current_proposal_revision=status.head_commit_sha == expected_head,
                approved_review_count=status.approved_review_count,
                pull_request_url=status.web_url,
                updated_at=status.updated_at,
            )

        return read_status
