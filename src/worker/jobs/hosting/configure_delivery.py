"""Configure approved GitHub environments and report the provider observation."""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from ownlayer_contracts.hosting import (
    HostingExecutionContextRequest,
    HostingExecutionResultMessage,
    configure_hosting_delivery,
    hosting_delivery_configuration_result,
)
from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
)
from worker.errors import WorkerFailure
from worker.jobs.hosting.common import _error_code, _operation_error
from worker.jobs.hosting.contracts import (
    HostingExecutionContextReader,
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
        context: HostingExecutionContextReader,
        github: GitHubDeploymentProvider,
        server_context: HostingServerCredentialContextReader | None,
        recovery: OutboxRecovery,
    ) -> None:
        self._context = context
        self._github = github
        self._server_context = server_context
        self._recovery = recovery

    async def execute(self, project_id: UUID, revision: int) -> bool:
        try:
            loaded = await self._context.load_delivery_configuration(
                HostingExecutionContextRequest(project_id=project_id, revision=revision)
            )
            if self._server_context is None:
                raise _operation_error(
                    "server_credentials_unavailable",
                    "Authorized server credential context is unavailable",
                    "unavailable",
                )
            environments = {item.name: item for item in loaded.environments}
            servers = {item.server_id: item for item in loaded.servers}
            delivery_environments: list[GitHubDeploymentEnvironment] = []
            for name in ("development", "production"):
                environment = environments.get(name)
                if environment is None:
                    raise _operation_error(
                        "environment_hosting_changed",
                        "Approved environment hosting is unavailable",
                        "conflict",
                    )
                server = servers.get(environment.server_id)
                if server is None or not server.verified or not server.configuration_succeeded:
                    raise _operation_error(
                        "server_runtime_not_configured",
                        "Server runtime is not configured",
                        "conflict",
                    )
                credential = await self._server_context.get(
                    HostingServerCredentialContextRequest(
                        project_id=project_id,
                        onboarding_revision=revision,
                        server_id=server.server_id,
                        expected_server_version=server.server_version,
                    )
                )
                if (
                    credential.project_id != project_id
                    or credential.onboarding_revision != revision
                    or credential.server_id != server.server_id
                    or credential.expected_server_version != server.server_version
                ):
                    raise _operation_error(
                        "server_credentials_unavailable",
                        "Authorized server credentials are unavailable",
                        "conflict",
                    )
                reviewer_ids = environment.required_reviewer_ids
                delivery_environments.append(
                    _environment(
                        name, credential, environment.domain, reviewer_ids, environment.ssh_username
                    )
                )
            installation = GitHubInstallation(loaded.installation_id)
            for github_environment in delivery_environments:
                await self._github.configure_deployment_environment(
                    installation, loaded.repository_slug, github_environment
                )
            result = HostingExecutionResultMessage(
                project_id=project_id,
                revision=revision,
                outcome="succeeded",
                occurred_at=datetime.now(UTC),
            )
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._recovery.rearm(
                    (configure_hosting_delivery(project_id, revision),),
                    cooldown=timedelta(seconds=30),
                )
                return False
            result = HostingExecutionResultMessage(
                project_id=project_id,
                revision=revision,
                outcome="failed",
                occurred_at=datetime.now(UTC),
                error_code=_error_code(error.code),
            )
        await self._recovery.enqueue((hosting_delivery_configuration_result(result),))
        return result.outcome == "succeeded"


def _environment(
    name: Literal["development", "production"],
    server: HostingServerCredentialContext,
    domain: str,
    reviewer_ids: tuple[int, ...],
    ssh_username: str,
) -> GitHubDeploymentEnvironment:
    return GitHubDeploymentEnvironment(
        name=name,
        required_reviewer_ids=reviewer_ids,
        secrets=(
            GitHubEnvironmentSecret("DEPLOYMENT_ENDPOINT_URL", f"https://{domain}"),
            GitHubEnvironmentSecret("DEPLOY_SSH_HOST", server.hostname),
            GitHubEnvironmentSecret("DEPLOY_SSH_PORT", str(server.port)),
            GitHubEnvironmentSecret("DEPLOY_SSH_USER", ssh_username),
            GitHubEnvironmentSecret(
                "DEPLOY_SSH_PRIVATE_KEY", server.private_key.get_secret_value()
            ),
            GitHubEnvironmentSecret("DEPLOY_SSH_HOST_KEY_FINGERPRINT", server.host_key_fingerprint),
        ),
    )
