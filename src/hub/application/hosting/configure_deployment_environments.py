"""Configure customer-owned GitHub environments and encrypted VPS credentials."""

from dataclasses import dataclass
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hub.application.interfaces.infrastructure import (
    ServerCredentialCipher,
    ServerCredentialCipherError,
    SshPrivateKey,
)
from hub.application.interfaces.onboarding import DeliveryServerContext, HostingAccess
from hub.application.interfaces.source_control import (
    GitHubDeploymentEnvironment,
    GitHubDeploymentEnvironmentProvider,
    GitHubEnvironmentSecret,
    GitHubInstallation,
    GitHubRepositoryAccess,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.infrastructure.server import (
    DEPLOYMENT_SSH_USERNAME,
    CustomerServerStatus,
    CustomerVps,
)
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.projects.project import Project
from hub.domain.source_control.connection import SourceControlProvider
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, command_handler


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
    project: Project
    service_configuration_revision: int
    onboarding_revision: int
    result_revision: int
    repository_id: UUID
    slug: str
    credential: GitHubInstallation
    development: GitHubDeploymentEnvironment
    production: GitHubDeploymentEnvironment


@command_handler(ConfigureDeploymentEnvironmentsCommand, external_io=True)
class ConfigureDeploymentEnvironmentsHandler:
    def __init__(
        self,
        hosting: HostingAccess,
        repository_access: GitHubRepositoryAccess,
        server_cipher: ServerCredentialCipher | None,
        github: GitHubDeploymentEnvironmentProvider,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._hosting = hosting
        self._repository_access = repository_access
        self._server_cipher = server_cipher
        self._github = github
        self._principal = principal

    async def execute(
        self, command: ConfigureDeploymentEnvironmentsCommand
    ) -> ConfigureDeploymentEnvironmentsResult:
        prepared = await self._prepare(command)
        # Verify the production gate before uploading credentials to either environment.
        await self._github.configure_deployment_environment(
            prepared.credential, prepared.slug, prepared.production
        )
        await self._github.configure_deployment_environment(
            prepared.credential, prepared.slug, prepared.development
        )
        result = ConfigureDeploymentEnvironmentsResult(
            project_id=command.project_id,
            repository_id=prepared.repository_id,
            environments=("development", "production"),
            secret_names=tuple(item.name for item in prepared.development.secrets),
            onboarding_revision=prepared.result_revision,
        )
        return await self._persist(
            command,
            result,
            expected_project=prepared.project,
            expected_service_configuration_revision=prepared.service_configuration_revision,
        )

    async def _prepare(
        self, command: ConfigureDeploymentEnvironmentsCommand
    ) -> _PreparedEnvironmentConfiguration:
        if self._server_cipher is None:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "Customer server credential resolution is not configured",
                kind="unavailable",
            )
        context = await self._hosting.get_configuration_context(command.project_id)
        project = context.project
        onboarding = context.onboarding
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
        access = await self._repository_access.get_repository_provider_access(
            project_id=project.id,
            repository_id=repository.id,
        )
        server_contexts = await self._hosting.get_delivery_server_contexts(
            organization_id=project.organization_id,
            server_ids=(parameters.development_server_id, parameters.production_server_id),
        )
        development_context, production_context = server_contexts
        development, development_key = self._verified_server(development_context)
        production, production_key = self._verified_server(production_context)
        if development.id == production.id:
            raise HubApplicationError(
                "distinct_customer_servers_required",
                "Development and production require distinct customer servers",
                kind="invalid",
            )
        for server_context in (development_context, production_context):
            operation = None if server_context is None else server_context.configuration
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
        if configuring is not onboarding and not await self._hosting.save_onboarding(
            configuring,
            expected_revision=onboarding.revision,
            principal=self._principal,
            operation=command,
            expected_project=project,
            expected_service_configuration_revision=(service.id, service.configuration_revision),
        ):
            raise HubApplicationError(
                "delivery_configuration_changed",
                "Project onboarding changed while delivery was configured",
                kind="conflict",
            )
        return _PreparedEnvironmentConfiguration(
            project=project,
            service_configuration_revision=service.configuration_revision,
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

    async def _persist(
        self,
        command: ConfigureDeploymentEnvironmentsCommand,
        result: ConfigureDeploymentEnvironmentsResult,
        *,
        expected_project: Project,
        expected_service_configuration_revision: int,
    ) -> ConfigureDeploymentEnvironmentsResult:
        if result.project_id != command.project_id:
            raise HubApplicationError(
                "delivery_configuration_changed",
                "Project onboarding changed while delivery was configured",
                kind="conflict",
            )
        context = await self._hosting.get_configuration_context(command.project_id)
        onboarding = context.onboarding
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
        service = context.service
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
            if not await self._hosting.save_onboarding(
                configured,
                expected_revision=onboarding.revision,
                principal=self._principal,
                operation=command,
                expected_project=expected_project,
                expected_service_configuration_revision=(
                    onboarding.parameters.service_id,
                    expected_service_configuration_revision,
                ),
            ):
                raise HubApplicationError(
                    "delivery_configuration_changed",
                    "Project onboarding changed while delivery was configured",
                    kind="conflict",
                )
        return result

    def _verified_server(
        self, context: DeliveryServerContext | None
    ) -> tuple[CustomerVps, SshPrivateKey]:
        if context is None:
            raise HubApplicationError("server_not_found", "Server not found", kind="not_found")
        server = context.server
        if server.status is not CustomerServerStatus.VERIFIED:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "A verified customer server is required",
                kind="conflict",
            )
        assert self._server_cipher is not None
        if context.deployment_credential is None or context.deployment_key_id is None:
            raise HubApplicationError(
                "deployment_credentials_unavailable",
                "The dedicated deployment identity has not been configured",
                kind="conflict",
            )
        try:
            private_key = self._server_cipher.decrypt(
                server_id=server.id,
                organization_id=server.organization_id,
                ciphertext=context.deployment_credential,
                key_id=context.deployment_key_id,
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
