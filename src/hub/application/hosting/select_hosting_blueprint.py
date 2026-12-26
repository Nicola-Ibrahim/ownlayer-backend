"""Accept a blueprint for verified service, environment, and VPS identities."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.infrastructure import CustomerVpsRepository
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import ConnectedRepositoryRepository
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.hosting.blueprint import (
    FASTAPI_VPS_POSTGRESQL_V1_2,
    HostingBlueprintParameters,
)
from hub.domain.hosting.onboarding import (
    ProjectOnboarding,
    ProjectOnboardingStage,
)
from hub.domain.infrastructure.server import CustomerServerStatus
from hub.domain.projects.environment import EnvironmentDomain, EnvironmentLifetime
from hub.domain.source_control.source_preparation import SourcePreparationStatus
from shared.mediator import AuthorizationMetadata, Command, command_handler


class SelectHostingBlueprintResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    stage: ProjectOnboardingStage
    revision: int
    source_preparation_id: UUID
    source_commit_sha: str
    blueprint_id: str
    blueprint_version: str
    service_id: UUID
    development_environment_id: UUID
    production_environment_id: UUID
    development_server_id: UUID
    production_server_id: UUID
    development_domain: str
    production_domain: str
    development_host_key_fingerprint: str
    production_host_key_fingerprint: str


class SelectHostingBlueprintCommand(BaseModel, Command[SelectHostingBlueprintResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.blueprints.select", resource="project_onboarding"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    blueprint_id: str = Field(min_length=1, max_length=100)
    blueprint_version: str = Field(min_length=1, max_length=32)
    service_id: UUID
    source_preparation_id: UUID
    development_environment_id: UUID
    production_environment_id: UUID
    development_server_id: UUID
    production_server_id: UUID
    development_domain: str = Field(min_length=1, max_length=253)
    production_domain: str = Field(min_length=1, max_length=253)


@command_handler(SelectHostingBlueprintCommand)
class SelectHostingBlueprintHandler:
    def __init__(
        self,
        onboardings: ProjectOnboardingRepository,
        projects: ProjectRepository,
        services: ServiceRepository,
        integrations: ConnectedRepositoryRepository,
        servers: CustomerVpsRepository,
        source_preparations: SourcePreparationRepository,
    ) -> None:
        self._onboardings = onboardings
        self._projects = projects
        self._services = services
        self._integrations = integrations
        self._servers = servers
        self._source_preparations = source_preparations

    async def execute(self, command: SelectHostingBlueprintCommand) -> SelectHostingBlueprintResult:
        if (
            command.blueprint_id != FASTAPI_VPS_POSTGRESQL_V1_2.id
            or command.blueprint_version != FASTAPI_VPS_POSTGRESQL_V1_2.version
        ):
            raise HubApplicationError(
                "hosting_blueprint_not_found",
                "Hosting blueprint version was not found",
                kind="not_found",
            )
        onboarding = await self._onboardings.get_for_update(project_id=command.project_id)
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        project = await self._projects.get_for_update(command.project_id)
        if project is None:
            raise HubApplicationError("project_not_found", "Project not found", kind="not_found")
        await self._projects.lock_environment_definition(
            project_id=command.project_id,
            environment_id=command.development_environment_id,
        )
        await self._projects.lock_environment_definition(
            project_id=command.project_id,
            environment_id=command.production_environment_id,
        )
        service = await self._services.get(project_id=project.id, service_id=command.service_id)
        if service is None:
            raise HubApplicationError("service_not_found", "Service not found", kind="not_found")
        repository = await self._integrations.get_repository_state(
            project_id=project.id, repository_id=service.source_repository_id
        )
        if repository is None or not repository.connected:
            raise HubApplicationError(
                "repository_not_found",
                "Connected service repository was not found",
                kind="not_found",
            )
        source_preparation = await self._source_preparations.get(
            project_id=project.id, preparation_id=command.source_preparation_id
        )
        if (
            source_preparation is None
            or source_preparation.repository_id != service.source_repository_id
        ):
            raise HubApplicationError(
                "source_preparation_not_found", "Source preparation was not found", kind="not_found"
            )
        inspection = source_preparation.result
        if source_preparation.status is not SourcePreparationStatus.SUCCEEDED or inspection is None:
            raise HubApplicationError(
                "source_preparation_incomplete",
                "Complete source preparation for the service repository before selecting a "
                "blueprint",
                kind="conflict",
            )
        if inspection.application_type != "fastapi":
            raise HubApplicationError(
                "unsupported_application_type",
                "The selected blueprint supports FastAPI repositories only",
                kind="invalid",
            )
        dockerfile_exists = service.specification.dockerfile in inspection.dockerfile_paths
        if inspection.dockerfile_paths and not dockerfile_exists:
            raise HubApplicationError(
                "dockerfile_selection_required",
                "The configured Dockerfile does not match the repository. Update the service to "
                "use an existing Dockerfile.",
                kind="invalid",
            )
        if not dockerfile_exists:
            if inspection.application_module is None:
                raise HubApplicationError(
                    "application_module_required",
                    "FastAPI entry point is ambiguous. Start source preparation again with "
                    "application_module set to module:app.",
                    kind="invalid",
                )
            manifest_path = inspection.dependency_manifest_path
            if manifest_path is None:
                raise HubApplicationError(
                    "dependency_manifest_required",
                    "Dependency manifest is missing or ambiguous. Start source preparation "
                    "again with dependency_manifest_path set.",
                    kind="invalid",
                )
            context = service.specification.build_context
            if context != "." and not manifest_path.startswith(context + "/"):
                raise HubApplicationError(
                    "dependency_manifest_outside_build_context",
                    "The selected dependency manifest must be inside the service build context",
                    kind="invalid",
                )

        development = next(
            (
                item
                for item in project.environments
                if item.id == command.development_environment_id
            ),
            None,
        )
        production = next(
            (item for item in project.environments if item.id == command.production_environment_id),
            None,
        )
        if (
            development is None
            or production is None
            or development.id == production.id
            or development.name.value != "development"
            or production.name.value != "production"
            or development.lifetime is not EnvironmentLifetime.PERSISTENT
            or production.lifetime is not EnvironmentLifetime.PERSISTENT
        ):
            raise HubApplicationError(
                "persistent_environments_required",
                "Blueprint requires distinct persistent development and production environments",
                kind="invalid",
            )
        development_record = await self._servers.get_for_update(
            organization_id=project.organization_id,
            server_id=command.development_server_id,
        )
        production_record = await self._servers.get_for_update(
            organization_id=project.organization_id,
            server_id=command.production_server_id,
        )
        if development_record is None or production_record is None:
            raise HubApplicationError(
                "server_not_found", "Organization server was not found", kind="not_found"
            )
        development_server = development_record[0]
        production_server = production_record[0]
        if (
            development_server.id == production_server.id
            or development_server.status is not CustomerServerStatus.VERIFIED
            or production_server.status is not CustomerServerStatus.VERIFIED
        ):
            raise HubApplicationError(
                "verified_servers_required",
                "Blueprint requires two distinct verified customer servers",
                kind="invalid",
            )
        try:
            parameters = HostingBlueprintParameters(
                service_id=service.id,
                development_environment_id=development.id,
                production_environment_id=production.id,
                development_server_id=development_server.id,
                production_server_id=production_server.id,
                development_domain=command.development_domain,
                production_domain=command.production_domain,
                development_host_key_fingerprint=development_server.host_key_fingerprint,
                production_host_key_fingerprint=production_server.host_key_fingerprint,
            )
        except DomainError as error:
            raise HubApplicationError(
                "invalid_blueprint_parameters", "Blueprint parameters are invalid", kind="invalid"
            ) from error

        try:
            updated = onboarding.select_blueprint(
                blueprint=FASTAPI_VPS_POSTGRESQL_V1_2,
                parameters=parameters,
                source_preparation_id=source_preparation.id,
                source_commit_sha=inspection.source_revision.commit_sha,
            )
        except DomainError as error:
            raise HubApplicationError(
                "invalid_blueprint_selection", "Blueprint cannot be selected", kind="invalid"
            ) from error
        try:
            updated_project = project.assign_environment_hosting(
                environment_id=development.id,
                customer_server_id=development_server.id,
                domain=EnvironmentDomain(parameters.development_domain),
            ).assign_environment_hosting(
                environment_id=production.id,
                customer_server_id=production_server.id,
                domain=EnvironmentDomain(parameters.production_domain),
            )
        except DomainError as error:
            raise HubApplicationError(
                "invalid_environment_hosting",
                "Persistent environment hosting assignment is invalid",
                kind="invalid",
            ) from error
        if updated_project != project and not await self._projects.save(updated_project):
            raise HubApplicationError(
                "project_changed", "Project changed while hosting was selected", kind="conflict"
            )
        if updated == onboarding:
            return _result(onboarding)
        if not await self._onboardings.save(updated, expected_revision=onboarding.revision):
            raise HubApplicationError(
                "project_onboarding_conflict",
                "Project onboarding changed concurrently",
                kind="conflict",
            )
        return _result(updated)


def _result(onboarding: ProjectOnboarding) -> SelectHostingBlueprintResult:
    assert (
        onboarding.blueprint is not None
        and onboarding.parameters is not None
        and onboarding.source_preparation_id is not None
        and onboarding.source_commit_sha is not None
    )
    parameters = onboarding.parameters
    return SelectHostingBlueprintResult(
        project_id=onboarding.project_id,
        stage=onboarding.stage,
        revision=onboarding.revision,
        source_preparation_id=onboarding.source_preparation_id,
        source_commit_sha=onboarding.source_commit_sha,
        blueprint_id=onboarding.blueprint.id,
        blueprint_version=onboarding.blueprint.version,
        service_id=parameters.service_id,
        development_environment_id=parameters.development_environment_id,
        production_environment_id=parameters.production_environment_id,
        development_server_id=parameters.development_server_id,
        production_server_id=parameters.production_server_id,
        development_domain=parameters.development_domain,
        production_domain=parameters.production_domain,
        development_host_key_fingerprint=parameters.development_host_key_fingerprint,
        production_host_key_fingerprint=parameters.production_host_key_fingerprint,
    )
