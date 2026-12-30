"""Configure GitHub deployment environments for the accepted hosting setup."""

from datetime import timedelta
from typing import Literal
from uuid import UUID

from hub.domain.infrastructure.server import (
    DEPLOYMENT_SSH_USERNAME,
    CustomerServerStatus,
)
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.source_control.connection import SourceControlProvider
from ownlayer_contracts.hosting import (
    configure_hosting_delivery,
)
from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
)
from worker.errors import WorkerFailure
from worker.jobs.hosting.common import _error_code, _operation_error
from worker.jobs.hosting.contracts import (
    HostingDeliveryExecution,
    HostingServerCredentialContextReader,
)
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import (
    GitHubDeploymentEnvironment,
    GitHubDeploymentProvider,
    GitHubEnvironmentSecret,
)


class ConfigureHostingDeliveryJob:
    def __init__(
        self,
        execution: HostingDeliveryExecution,
        github: GitHubDeploymentProvider,
        server_context: HostingServerCredentialContextReader | None,
        recovery: OutboxRecovery,
    ) -> None:
        self._execution = execution
        self._github = github
        self._server_context = server_context
        self._recovery = recovery

    async def execute(self, project_id: UUID, revision: int) -> bool:
        try:
            loaded = await self._execution.load_delivery_configuration(
                project_id=project_id, revision=revision
            )
            if loaded is None:
                return False
            onboarding = loaded.onboarding
            parameters = onboarding.parameters
            if parameters is None:
                return False
            repository, connection = loaded.repository, loaded.connection
            if not repository.connected or repository.provider is not SourceControlProvider.GITHUB:
                raise _operation_error(
                    "repository_not_found", "Connected GitHub repository was not found", "conflict"
                )
            if not connection.connected or connection.installation_id is None:
                raise _operation_error(
                    "connector_disconnected", "GitHub is disconnected", "conflict"
                )
            project = loaded.project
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
            resolved = []
            for record in loaded.servers:
                server = record.server
                if (
                    server.status is not CustomerServerStatus.VERIFIED
                    or record.status is not ServerConfigurationStatus.SUCCEEDED
                    or record.operation_id is None
                    or record.generation is None
                ):
                    raise _operation_error(
                        "server_runtime_not_configured",
                        "Server runtime is not configured",
                        "conflict",
                    )
                if self._server_context is None:
                    raise _operation_error(
                        "server_credentials_unavailable",
                        "Authorized server credential context is unavailable",
                        "unavailable",
                    )
                credential = await self._server_context.get(
                    HostingServerCredentialContextRequest(
                        project_id=project.id,
                        onboarding_revision=revision,
                        server_id=server.id,
                        expected_server_version=server.version,
                    )
                )
                if (
                    credential.project_id != project.id
                    or credential.onboarding_revision != revision
                    or credential.server_id != server.id
                    or credential.expected_server_version != server.version
                ):
                    raise _operation_error(
                        "server_credentials_unavailable",
                        "Authorized server credentials are unavailable",
                        "conflict",
                    )
                resolved.append(credential)
            if parameters.development_server_id == parameters.production_server_id:
                raise _operation_error(
                    "distinct_customer_servers_required",
                    "Development and production require distinct servers",
                    "invalid",
                )
            delivery_environments = (
                _environment(
                    "development",
                    resolved[0],
                    development_environment.domain.value,
                    (),
                ),
                _environment(
                    "production",
                    resolved[1],
                    production_environment.domain.value,
                    onboarding.production_reviewer_ids,
                ),
            )
            assert connection.installation_id is not None
            for environment in delivery_environments:
                await self._github.configure_deployment_environment(
                    GitHubInstallation(connection.installation_id),
                    repository.slug.value,
                    environment,
                )
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._recovery.rearm(
                    (configure_hosting_delivery(project_id, revision),),
                    cooldown=timedelta(seconds=30),
                )
                return False
            await self._execution.fail_delivery_configuration(
                project_id=project_id,
                revision=revision,
                code=_error_code(error.code),
            )
            return False
        return await self._execution.complete_delivery_configuration(
            project_id=project_id, revision=revision
        )


def _environment(
    name: Literal["development", "production"],
    server: HostingServerCredentialContext,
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
            GitHubEnvironmentSecret(
                "DEPLOY_SSH_PRIVATE_KEY", server.private_key.get_secret_value()
            ),
            GitHubEnvironmentSecret("DEPLOY_SSH_HOST_KEY_FINGERPRINT", server.host_key_fingerprint),
        ),
    )
