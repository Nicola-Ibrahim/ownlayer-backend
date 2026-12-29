"""Remove managed deployment credentials from GitHub environments."""

from datetime import timedelta
from uuid import UUID

from shared.contracts.hub.hosting import (
    HostingDeliveryDisconnectionRequested,
)
from worker.errors import WorkerFailure
from worker.jobs.hosting.common import _MANAGED_SECRET_NAMES, _error_code, _operation_error
from worker.jobs.hosting.contracts import HostingDeliveryExecution
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubDeploymentProvider


class DisconnectHostingDeliveryJob:
    def __init__(
        self,
        execution: HostingDeliveryExecution,
        github: GitHubDeploymentProvider,
        recovery: OutboxRecovery,
    ) -> None:
        self._execution = execution
        self._github = github
        self._recovery = recovery

    async def execute(self, project_id: UUID, revision: int) -> bool:
        try:
            loaded = await self._execution.load_disconnection(
                project_id=project_id, revision=revision
            )
            if loaded is None:
                return False
            repository, connection = loaded.repository, loaded.connection
            if (
                not repository.connected
                or not connection.connected
                or connection.installation_id is None
            ):
                raise _operation_error(
                    "connector_disconnected",
                    "Reconnect GitHub to finish delivery disconnection",
                    "conflict",
                )
            assert connection.installation_id is not None
            for environment in ("development", "production"):
                for secret_name in _MANAGED_SECRET_NAMES:
                    await self._github.delete_deployment_environment_secret(
                        GitHubInstallation(connection.installation_id),
                        repository.slug.value,
                        environment,
                        secret_name,
                    )
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._recovery.rearm(
                    (HostingDeliveryDisconnectionRequested(project_id, revision),),
                    cooldown=timedelta(seconds=30),
                )
                return False
            await self._execution.fail_disconnection(
                project_id=project_id,
                revision=revision,
                code=_error_code(error.code),
            )
            return False
        return await self._execution.complete_disconnection(
            project_id=project_id, revision=revision
        )
