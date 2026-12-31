"""Remove managed credentials from approved GitHub environments."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from ownlayer_contracts.hosting import (
    HostingExecutionContextRequest,
    HostingExecutionResultMessage,
    disconnect_hosting_delivery,
    hosting_delivery_disconnection_result,
)
from worker.errors import WorkerFailure
from worker.jobs.hosting.common import _MANAGED_SECRET_NAMES, _error_code, _operation_error
from worker.jobs.hosting.contracts import HostingExecutionContextReader
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubDeploymentProvider


class DisconnectHostingDeliveryJob:
    def __init__(
        self,
        context: HostingExecutionContextReader,
        github: GitHubDeploymentProvider,
        recovery: OutboxRecovery,
    ) -> None:
        self._context = context
        self._github = github
        self._recovery = recovery

    async def execute(self, project_id: UUID, revision: int) -> bool:
        try:
            loaded = await self._context.load_disconnection(
                HostingExecutionContextRequest(project_id=project_id, revision=revision)
            )
            if loaded.installation_id < 1:
                raise _operation_error(
                    "connector_disconnected",
                    "Reconnect GitHub to finish delivery disconnection",
                    "conflict",
                )
            installation = GitHubInstallation(loaded.installation_id)
            for environment in ("development", "production"):
                for secret_name in _MANAGED_SECRET_NAMES:
                    await self._github.delete_deployment_environment_secret(
                        installation, loaded.repository_slug, environment, secret_name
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
                    (disconnect_hosting_delivery(project_id, revision),),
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
        await self._recovery.enqueue((hosting_delivery_disconnection_result(result),))
        return result.outcome == "succeeded"
