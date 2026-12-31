"""Read durable project onboarding progress."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.infrastructure import ServerConfigurationRepository
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus


class ProjectOnboardingResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    stage: ProjectOnboardingStage
    revision: int
    source_preparation_id: UUID | None
    source_commit_sha: str | None
    blueprint_id: str | None
    blueprint_version: str | None
    service_id: UUID | None
    development_environment_id: UUID | None
    production_environment_id: UUID | None
    development_server_id: UUID | None
    production_server_id: UUID | None
    development_domain: str | None
    production_domain: str | None
    configuration_pull_request_number: int | None
    configuration_branch: str | None
    configuration_pull_request_url: str | None
    configuration_head_commit_sha: str | None
    production_reviewer_ids: tuple[int, ...]
    failure_code: str | None
    completed_at: datetime | None
    completion_deployment_id: UUID | None
    development_server_configuration_operation_id: UUID | None
    development_server_configuration_status: ServerConfigurationStatus | None
    production_server_configuration_operation_id: UUID | None
    production_server_configuration_status: ServerConfigurationStatus | None


class GetProjectOnboardingQuery(BaseModel, Query[ProjectOnboardingResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.get", resource="project_onboarding"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID


@query_handler(GetProjectOnboardingQuery)
class GetProjectOnboardingHandler:
    def __init__(
        self,
        onboardings: ProjectOnboardingRepository,
        server_configurations: ServerConfigurationRepository,
    ) -> None:
        self._onboardings = onboardings
        self._server_configurations = server_configurations

    async def execute(self, query: GetProjectOnboardingQuery) -> ProjectOnboardingResult:
        onboarding = await self._onboardings.get(project_id=query.project_id)
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        result = project_onboarding_result(onboarding)
        parameters = onboarding.parameters
        if parameters is None:
            return result
        development = await self._server_configurations.get_latest(
            organization_id=onboarding.organization_id,
            server_id=parameters.development_server_id,
        )
        production = await self._server_configurations.get_latest(
            organization_id=onboarding.organization_id,
            server_id=parameters.production_server_id,
        )
        return result.model_copy(
            update={
                "development_server_configuration_operation_id": (
                    None if development is None else development.id
                ),
                "development_server_configuration_status": (
                    None if development is None else development.status
                ),
                "production_server_configuration_operation_id": (
                    None if production is None else production.id
                ),
                "production_server_configuration_status": (
                    None if production is None else production.status
                ),
            }
        )


def project_onboarding_result(onboarding: ProjectOnboarding) -> ProjectOnboardingResult:
    parameters = onboarding.parameters
    blueprint = onboarding.blueprint
    return ProjectOnboardingResult(
        project_id=onboarding.project_id,
        stage=onboarding.stage,
        revision=onboarding.revision,
        source_preparation_id=onboarding.source_preparation_id,
        source_commit_sha=onboarding.source_commit_sha,
        blueprint_id=None if blueprint is None else blueprint.id,
        blueprint_version=None if blueprint is None else blueprint.version,
        service_id=None if parameters is None else parameters.service_id,
        development_environment_id=(
            None if parameters is None else parameters.development_environment_id
        ),
        production_environment_id=(
            None if parameters is None else parameters.production_environment_id
        ),
        development_server_id=None if parameters is None else parameters.development_server_id,
        production_server_id=None if parameters is None else parameters.production_server_id,
        development_domain=None if parameters is None else parameters.development_domain,
        production_domain=None if parameters is None else parameters.production_domain,
        configuration_pull_request_number=onboarding.configuration_pull_request_number,
        configuration_branch=onboarding.configuration_branch,
        configuration_pull_request_url=onboarding.configuration_pull_request_url,
        configuration_head_commit_sha=onboarding.configuration_head_commit_sha,
        production_reviewer_ids=onboarding.production_reviewer_ids,
        failure_code=onboarding.failure_code,
        completed_at=onboarding.completed_at,
        completion_deployment_id=onboarding.completion_deployment_id,
        development_server_configuration_operation_id=None,
        development_server_configuration_status=None,
        production_server_configuration_operation_id=None,
        production_server_configuration_status=None,
    )
