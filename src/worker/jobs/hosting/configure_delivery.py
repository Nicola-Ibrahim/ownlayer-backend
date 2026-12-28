"""Configure GitHub deployment environments for the accepted hosting setup."""

from typing import Literal, cast
from uuid import UUID

from dishka import AsyncContainer

from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerCredentialCipher,
    ServerCredentialCipherError,
)
from hub.application.interfaces.onboarding import (
    ProjectOnboardingRepository,
)
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    SourceControlConnectionRepository,
)
from hub.application.messages.hosting import (
    HostingDeliveryConfigurationRequested,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.infrastructure.server import (
    DEPLOYMENT_SSH_USERNAME,
    CustomerServerStatus,
    CustomerVps,
)
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository
from shared.infra.action import execute_in_action
from worker.jobs.hosting.common import _error_code, _operation_error, _rearm
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import (
    GitHubDeploymentEnvironment,
    GitHubDeploymentProvider,
    GitHubEnvironmentSecret,
)


class ConfigureHostingDeliveryJob:
    def __init__(
        self,
        container: AsyncContainer,
        github: GitHubDeploymentProvider,
        server_cipher: ServerCredentialCipher | None,
    ) -> None:
        self._container = container
        self._github = github
        self._server_cipher = server_cipher

    async def execute(self, project_id: UUID, revision: int) -> bool:
        async def load(
            action: AsyncContainer,
        ) -> (
            tuple[
                ConnectedRepository,
                SourceControlConnection,
                tuple[GitHubDeploymentEnvironment, GitHubDeploymentEnvironment],
            ]
            | None
        ):
            onboardings = await action.get(ProjectOnboardingRepository)
            onboarding = await onboardings.get(project_id=project_id)
            if (
                onboarding is None
                or onboarding.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURING
                or onboarding.revision != revision
                or onboarding.parameters is None
            ):
                return None
            projects = await action.get(ProjectRepository)
            repositories = await action.get(ConnectedRepositoryStore)
            services = await action.get(ServiceRepository)
            connections = await action.get(SourceControlConnectionRepository)
            project = await projects.get(project_id)
            if project is None:
                raise _operation_error("project_not_found", "Project was not found", "not_found")
            parameters = onboarding.parameters
            service = await services.get(project_id=project_id, service_id=parameters.service_id)
            if service is None:
                raise _operation_error("service_not_found", "Service was not found", "not_found")
            repository = await repositories.get_repository_state(
                project_id=project_id, repository_id=service.source_repository_id
            )
            if (
                repository is None
                or not repository.connected
                or repository.provider is not SourceControlProvider.GITHUB
            ):
                raise _operation_error(
                    "repository_not_found", "Connected GitHub repository was not found", "conflict"
                )
            connection = await connections.get_source_control_connection(
                project_id=project_id, connector_id=repository.connection_id
            )
            if connection is None or not connection.connected or connection.installation_id is None:
                raise _operation_error(
                    "connector_disconnected", "GitHub is disconnected", "conflict"
                )
            environments = {item.id: item for item in project.environments}
            development_environment = environments.get(parameters.development_environment_id)
            production_environment = environments.get(parameters.production_environment_id)
            if (
                development_environment is None
                or production_environment is None
                or development_environment.domain is None
                or production_environment.domain is None
            ):
                raise _operation_error(
                    "environment_hosting_changed",
                    "Approved environment hosting is unavailable",
                    "conflict",
                )
            servers = await action.get(CustomerVpsRepository)
            configurations = await action.get(ServerConfigurationRepository)
            resolved = []
            for server_id in (
                parameters.development_server_id,
                parameters.production_server_id,
            ):
                server_record = await servers.get_for_update(
                    organization_id=project.organization_id, server_id=server_id
                )
                latest = await configurations.get_latest(
                    organization_id=project.organization_id, server_id=server_id
                )
                if server_record is None:
                    raise _operation_error("server_not_found", "Server was not found", "not_found")
                server, ciphertext, key_id = server_record
                if (
                    server.status is not CustomerServerStatus.VERIFIED
                    or ciphertext is None
                    or key_id is None
                    or latest is None
                    or latest.status is not ServerConfigurationStatus.SUCCEEDED
                ):
                    raise _operation_error(
                        "server_runtime_not_configured",
                        "Server runtime is not configured",
                        "conflict",
                    )
                if self._server_cipher is None:
                    raise _operation_error(
                        "server_credentials_unavailable",
                        "Server credential decryption is unavailable",
                        "unavailable",
                    )
                try:
                    private_key = self._server_cipher.decrypt(
                        server_id=server.id,
                        organization_id=server.organization_id,
                        ciphertext=ciphertext,
                        key_id=key_id,
                    )
                except ServerCredentialCipherError as error:
                    raise _operation_error(
                        "server_credentials_unavailable",
                        "Server credentials could not be resolved",
                        "unavailable",
                    ) from error
                resolved.append((server, private_key.value))
            if parameters.development_server_id == parameters.production_server_id:
                raise _operation_error(
                    "distinct_customer_servers_required",
                    "Development and production require distinct servers",
                    "invalid",
                )
            development = _environment(
                "development",
                resolved[0][0],
                resolved[0][1],
                development_environment.domain.value,
                (),
            )
            production = _environment(
                "production",
                resolved[1][0],
                resolved[1][1],
                production_environment.domain.value,
                onboarding.production_reviewer_ids,
            )
            return repository, connection, (development, production)

        try:
            loaded = await execute_in_action(self._container, load)
            if loaded is None:
                return False
            repository, connection, environments = loaded
            assert connection.installation_id is not None
            for environment in environments:
                await self._github.configure_deployment_environment(
                    GitHubInstallation(connection.installation_id),
                    repository.slug.value,
                    environment,
                )
        except HubApplicationError as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await _rearm(
                    self._container, HostingDeliveryConfigurationRequested(project_id, revision)
                )
                return False
            await self._fail_delivery_configuration(project_id, revision, _error_code(error.code))
            return False

        async def persist(action: AsyncContainer) -> bool:
            onboardings = await action.get(ProjectOnboardingRepository)
            current = await onboardings.get_for_update(project_id=project_id)
            if (
                current is None
                or current.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURING
                or current.revision != revision
            ):
                return False
            return cast(
                bool,
                await onboardings.save(
                    current.complete_delivery_configuration(), expected_revision=revision
                ),
            )

        return await execute_in_action(self._container, persist)

    async def _fail_delivery_configuration(
        self, project_id: UUID, revision: int, code: str
    ) -> None:
        async def fail(action: AsyncContainer) -> None:
            onboardings = await action.get(ProjectOnboardingRepository)
            current = await onboardings.get_for_update(project_id=project_id)
            if (
                current is not None
                and current.stage is ProjectOnboardingStage.DELIVERY_CONFIGURING
                and current.revision == revision
            ):
                await onboardings.save(
                    current.fail_delivery_configuration(error_code=code), expected_revision=revision
                )

        await execute_in_action(self._container, fail)


def _environment(
    name: Literal["development", "production"],
    server: CustomerVps,
    private_key: str,
    domain: str,
    reviewer_ids: tuple[int, ...],
) -> GitHubDeploymentEnvironment:
    return GitHubDeploymentEnvironment(
        name=name,
        required_reviewer_ids=reviewer_ids,
        secrets=(
            GitHubEnvironmentSecret("DEPLOYMENT_ENDPOINT_URL", f"https://{domain}"),
            GitHubEnvironmentSecret("DEPLOY_SSH_HOST", server.hostname),
            GitHubEnvironmentSecret("DEPLOY_SSH_PORT", str(server.port)),
            GitHubEnvironmentSecret("DEPLOY_SSH_USER", DEPLOYMENT_SSH_USERNAME),
            GitHubEnvironmentSecret("DEPLOY_SSH_PRIVATE_KEY", private_key),
            GitHubEnvironmentSecret("DEPLOY_SSH_HOST_KEY_FINGERPRINT", server.host_key_fingerprint),
        ),
    )
