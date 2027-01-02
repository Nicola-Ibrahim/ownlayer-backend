"""Read a project and its customer hosting progress as one frontend summary."""

from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.hosting.get_project_onboarding import (
    ProjectOnboardingResult,
    project_onboarding_result,
)
from hub.application.interfaces.infrastructure import ServerConfigurationRepository
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.projects.get_project import GetProjectResult
from hub.application.services.create_service import ActiveServiceReleaseResult, ServiceResult
from hub.application.shared.errors import resource_not_found
from hub.domain.services.active_release import ActiveServiceRelease
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class GetProjectSummaryResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project: GetProjectResult
    services: tuple[ServiceResult, ...]
    onboarding: ProjectOnboardingResult | None


class GetProjectSummaryQuery(BaseModel, Query[GetProjectSummaryResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="services.list", resource="service"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    visibility: Literal["all", "assigned"] = "assigned"


@query_handler(GetProjectSummaryQuery)
class GetProjectSummaryHandler:
    def __init__(
        self,
        projects: ProjectRepository,
        services: ServiceRepository,
        onboardings: ProjectOnboardingRepository,
        server_configurations: ServerConfigurationRepository,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._projects = projects
        self._services = services
        self._onboardings = onboardings
        self._server_configurations = server_configurations
        self._principal = principal

    async def execute(self, query: GetProjectSummaryQuery) -> GetProjectSummaryResult:
        project = await self._projects.get_project(query.project_id)
        if project is None:
            raise resource_not_found()

        service_records = await self._services.list(
            project_id=query.project_id,
            user_id=self._principal.user_id,
            visibility=query.visibility,
        )
        active_releases = await self._services.list_active_releases(
            project_id=query.project_id,
            service_ids=tuple(service.id for service in service_records),
        )
        releases_by_service: dict[UUID, list[ActiveServiceRelease]] = {}
        for release in active_releases:
            releases_by_service.setdefault(release.service_id, []).append(release)

        onboarding = await self._onboardings.get(project_id=query.project_id)
        onboarding_result = None
        if onboarding is not None:
            onboarding_result = project_onboarding_result(onboarding)
            parameters = onboarding.parameters
            if parameters is not None:
                development = await self._server_configurations.get_latest(
                    organization_id=onboarding.organization_id,
                    server_id=parameters.development_server_id,
                )
                production = await self._server_configurations.get_latest(
                    organization_id=onboarding.organization_id,
                    server_id=parameters.production_server_id,
                )
                onboarding_result = onboarding_result.model_copy(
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

        return GetProjectSummaryResult(
            project=project,
            services=tuple(
                ServiceResult(
                    service_id=service.id,
                    project_id=service.project_id,
                    source_repository_id=service.source_repository_id,
                    configuration_revision=service.configuration_revision,
                    specification=service.specification,
                    active_releases=tuple(
                        ActiveServiceReleaseResult(
                            environment_id=release.environment_id,
                            deployment_id=release.deployment_id,
                            activated_at=release.activated_at,
                        )
                        for release in releases_by_service.get(service.id, ())
                    ),
                )
                for service in service_records
            ),
            onboarding=onboarding_result,
        )
