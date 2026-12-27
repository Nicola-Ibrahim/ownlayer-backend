"""Configure customer-owned GitHub environments and encrypted VPS credentials."""

from dataclasses import dataclass
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerCredentialCipher,
    ServerCredentialCipherError,
    SshPrivateKey,
)
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubDeploymentEnvironment,
    GitHubDeploymentEnvironmentProvider,
    GitHubEnvironmentSecret,
    GitHubInstallation,
    SourceControlQueries,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.queries import (
    get_repository_provider_access,
)
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.infrastructure.server import (
    DEPLOYMENT_SSH_USERNAME,
    CustomerServerStatus,
    CustomerVps,
)
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.source_control.connection import SourceControlProvider
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result


class ConfigureDeploymentEnvironmentsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    repository_id: UUID
    environments: tuple[str, str]
    secret_names: tuple[str, ...]
    onboarding_revision: int = Field(ge=4)


class ConfigureDeploymentEnvironmentsCommand(
    BaseModel, Command[ConfigureDeploymentEnvironmentsResult]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.delivery.configure", resource="project_onboarding"
    )

    project_id: UUID
    production_reviewer_ids: tuple[Annotated[int, Field(gt=0)], ...] = Field(
        min_length=1, max_length=6
    )

    @model_validator(mode="after")
    def require_unique_reviewers(self) -> "ConfigureDeploymentEnvironmentsCommand":
        if len(set(self.production_reviewer_ids)) != len(self.production_reviewer_ids):
            raise ValueError("Production reviewer identities must be unique")
        return self


@dataclass(frozen=True, slots=True)
class _PreparedEnvironmentConfiguration:
    onboarding_revision: int
    result_revision: int
    repository_id: UUID
    slug: str
    credential: GitHubInstallation
    development: GitHubDeploymentEnvironment
    production: GitHubDeploymentEnvironment


@command_handler(ConfigureDeploymentEnvironmentsCommand, staged=True, persists_result=True)
class ConfigureDeploymentEnvironmentsHandler:
    def __init__(
        self,
        projects: ProjectRepository,
        onboardings: ProjectOnboardingRepository,
        services: ServiceRepository,
        integrations: ConnectedRepositoryRepository,
        source_control_queries: SourceControlQueries,
        servers: CustomerVpsRepository,
        configurations: ServerConfigurationRepository,
        server_cipher: ServerCredentialCipher | None,
        github: GitHubDeploymentEnvironmentProvider,
    ) -> None:
        self._projects = projects
        self._onboardings = onboardings
        self._services = services
        self._integrations = integrations
        self._source_control_queries = source_control_queries
        self._servers = servers
        self._configurations = configurations
        self._server_cipher = server_cipher
        self._github = github

    async def prepare(
        self, command: ConfigureDeploymentEnvironmentsCommand
    ) -> DeferredExecution[ConfigureDeploymentEnvironmentsResult]:
        prepared = await self._prepare(command)
        github = self._github

        async def configure() -> ConfigureDeploymentEnvironmentsResult:
            # Verify the required production gate before uploading credentials to either
            # environment. A repository that cannot enforce approval must fail closed.
            await github.configure_deployment_environment(
                prepared.credential, prepared.slug, prepared.production
            )
            await github.configure_deployment_environment(
                prepared.credential, prepared.slug, prepared.development
            )
            return ConfigureDeploymentEnvironmentsResult(
                project_id=command.project_id,
                repository_id=prepared.repository_id,
                environments=("development", "production"),
                secret_names=tuple(item.name for item in prepared.development.secrets),
                onboarding_revision=prepared.result_revision,
            )

        return configure

    async def _prepare(
        self, command: ConfigureDeploymentEnvironmentsCommand
    ) -> _PreparedEnvironmentConfiguration:
        if self._server_cipher is None:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "Customer server credential resolution is not configured",
                kind="unavailable",
            )
        project = await self._projects.get(command.project_id)
        onboarding = await self._onboardings.get_for_update(project_id=command.project_id)
        if project is None:
            raise HubApplicationError("project_not_found", "Project not found", kind="not_found")
        if (
            onboarding is None
            or onboarding.stage
            not in {
                ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
                ProjectOnboardingStage.DELIVERY_CONFIGURED,
                ProjectOnboardingStage.DELIVERY_CONFIGURING,
            }
            or onboarding.parameters is None
        ):
            raise HubApplicationError(
                "configuration_approval_required",
                "Merge and approve the generated configuration before configuring delivery",
                kind="conflict",
            )
        parameters = onboarding.parameters
        service = await self._services.get(project_id=project.id, service_id=parameters.service_id)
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
        if repository.provider is not SourceControlProvider.GITHUB:
            raise HubApplicationError(
                "github_repository_required",
                "Deployment environment configuration currently requires GitHub",
                kind="invalid",
            )
        environments = {item.id: item for item in project.environments}
        development_environment = environments.get(parameters.development_environment_id)
        production_environment = environments.get(parameters.production_environment_id)
        if (
            development_environment is None
            or development_environment.customer_server_id != parameters.development_server_id
            or development_environment.domain is None
            or production_environment is None
            or production_environment.customer_server_id != parameters.production_server_id
            or production_environment.domain is None
        ):
            raise HubApplicationError(
                "environment_hosting_changed",
                "Project environment hosting no longer matches the approved configuration",
                kind="conflict",
            )
        access = await get_repository_provider_access(
            self._source_control_queries,
            project_id=project.id,
            repository_id=repository.id,
        )
        development, development_key = await self._verified_server(
            organization_id=project.organization_id,
            server_id=parameters.development_server_id,
        )
        production, production_key = await self._verified_server(
            organization_id=project.organization_id,
            server_id=parameters.production_server_id,
        )
        if development.id == production.id:
            raise HubApplicationError(
                "distinct_customer_servers_required",
                "Development and production require distinct customer servers",
                kind="invalid",
            )
        for server in (development, production):
            operation = await self._configurations.get_latest(
                organization_id=project.organization_id, server_id=server.id
            )
            if (
                operation is None
                or operation.status is not ServerConfigurationStatus.SUCCEEDED
                or operation.deployment_public_key is None
            ):
                raise HubApplicationError(
                    "server_runtime_not_configured",
                    "Configure the approved runtime on both servers before configuring delivery",
                    kind="conflict",
                )
        configuring = onboarding.begin_delivery_configuration()
        if configuring is not onboarding and not await self._onboardings.save(
            configuring, expected_revision=onboarding.revision
        ):
            raise HubApplicationError(
                "delivery_configuration_changed",
                "Project onboarding changed while delivery was configured",
                kind="conflict",
            )
        return _PreparedEnvironmentConfiguration(
            onboarding_revision=configuring.revision,
            result_revision=configuring.revision + 1,
            repository_id=repository.id,
            slug=access.slug,
            credential=access.installation,
            development=_environment(
                "development",
                development,
                development_key,
                development_environment.domain.value,
            ),
            production=_environment(
                "production",
                production,
                production_key,
                production_environment.domain.value,
                required_reviewer_ids=command.production_reviewer_ids,
            ),
        )

    async def persist(
        self,
        command: ConfigureDeploymentEnvironmentsCommand,
        result: ConfigureDeploymentEnvironmentsResult,
    ) -> Result[ConfigureDeploymentEnvironmentsResult]:
        if result.project_id != command.project_id:
            raise HubApplicationError(
                "delivery_configuration_changed",
                "Project onboarding changed while delivery was configured",
                kind="conflict",
            )
        onboarding = await self._onboardings.get_for_update(project_id=command.project_id)
        if (
            onboarding is None
            or onboarding.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURING
            or onboarding.parameters is None
        ):
            raise HubApplicationError(
                "delivery_configuration_changed",
                "Project onboarding changed while delivery was configured",
                kind="conflict",
            )
        if onboarding.revision + 1 != result.onboarding_revision:
            raise HubApplicationError(
                "delivery_configuration_changed",
                "Project onboarding changed while delivery was configured",
                kind="conflict",
            )
        service = await self._services.get(
            project_id=command.project_id,
            service_id=onboarding.parameters.service_id,
        )
        if service is None or service.source_repository_id != result.repository_id:
            raise HubApplicationError(
                "delivery_configuration_changed",
                "The configured repository no longer belongs to the selected service",
                kind="conflict",
            )
        configured = onboarding.complete_delivery_configuration()
        if configured.revision != result.onboarding_revision:
            raise HubApplicationError(
                "delivery_configuration_changed",
                "Project onboarding changed while delivery was configured",
                kind="conflict",
            )
        if configured is not onboarding:
            if not await self._onboardings.save(configured, expected_revision=onboarding.revision):
                raise HubApplicationError(
                    "delivery_configuration_changed",
                    "Project onboarding changed while delivery was configured",
                    kind="conflict",
                )
        return Result.ok(result)

    async def _verified_server(
        self, *, organization_id: UUID, server_id: UUID
    ) -> tuple[CustomerVps, SshPrivateKey]:
        record = await self._servers.get_for_update(
            organization_id=organization_id, server_id=server_id
        )
        if record is None:
            raise HubApplicationError("server_not_found", "Server not found", kind="not_found")
        server, _management_ciphertext, _management_key_id = record
        if server.status is not CustomerServerStatus.VERIFIED:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "A verified customer server is required",
                kind="conflict",
            )
        assert self._server_cipher is not None
        deployment_ciphertext, deployment_key_id = await self._servers.get_deployment_credential(
            organization_id=server.organization_id,
            server_id=server.id,
        )
        if deployment_ciphertext is None or deployment_key_id is None:
            raise HubApplicationError(
                "deployment_credentials_unavailable",
                "The dedicated deployment identity has not been configured",
                kind="conflict",
            )
        try:
            private_key = self._server_cipher.decrypt(
                server_id=server.id,
                organization_id=server.organization_id,
                ciphertext=deployment_ciphertext,
                key_id=deployment_key_id,
            )
        except ServerCredentialCipherError as error:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "Customer server credentials could not be resolved",
                kind="unavailable",
            ) from error
        return server, private_key


def _environment(
    name: Literal["development", "production"],
    server: CustomerVps,
    private_key: SshPrivateKey,
    endpoint_url: str,
    *,
    required_reviewer_ids: tuple[int, ...] = (),
) -> GitHubDeploymentEnvironment:
    return GitHubDeploymentEnvironment(
        name=name,
        required_reviewer_ids=required_reviewer_ids,
        secrets=(
            GitHubEnvironmentSecret("DEPLOYMENT_ENDPOINT_URL", f"https://{endpoint_url}"),
            GitHubEnvironmentSecret("DEPLOY_SSH_HOST", server.hostname),
            GitHubEnvironmentSecret("DEPLOY_SSH_PORT", str(server.port)),
            GitHubEnvironmentSecret("DEPLOY_SSH_USER", DEPLOYMENT_SSH_USERNAME),
            GitHubEnvironmentSecret("DEPLOY_SSH_PRIVATE_KEY", private_key.value),
            GitHubEnvironmentSecret("DEPLOY_SSH_HOST_KEY_FINGERPRINT", server.host_key_fingerprint),
        ),
    )
