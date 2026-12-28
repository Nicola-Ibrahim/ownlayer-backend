"""Remove managed deployment credentials from GitHub environments."""

from typing import cast
from uuid import UUID

from dishka import AsyncContainer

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
    HostingDeliveryDisconnectionRequested,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.source_control.connection import SourceControlConnection
from hub.domain.source_control.repository import ConnectedRepository
from shared.infra.action import execute_in_action
from worker.jobs.hosting.common import _MANAGED_SECRET_NAMES, _error_code, _operation_error, _rearm
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubDeploymentProvider


class DisconnectHostingDeliveryJob:
    def __init__(self, container: AsyncContainer, github: GitHubDeploymentProvider) -> None:
        self._container = container
        self._github = github

    async def execute(self, project_id: UUID, revision: int) -> bool:
        async def load(
            action: AsyncContainer,
        ) -> tuple[ConnectedRepository, SourceControlConnection] | None:
            onboardings = await action.get(ProjectOnboardingRepository)
            onboarding = await onboardings.get(project_id=project_id)
            if (
                onboarding is None
                or onboarding.stage is not ProjectOnboardingStage.DELIVERY_DISCONNECTING
                or onboarding.revision != revision
                or onboarding.parameters is None
            ):
                return None
            projects = await action.get(ProjectRepository)
            services = await action.get(ServiceRepository)
            repositories = await action.get(ConnectedRepositoryStore)
            connections = await action.get(SourceControlConnectionRepository)
            project = await projects.get(project_id)
            service = (
                None
                if onboarding.parameters is None
                else await services.get(
                    project_id=project_id, service_id=onboarding.parameters.service_id
                )
            )
            repository = (
                None
                if service is None
                else await repositories.get_repository_state(
                    project_id=project_id, repository_id=service.source_repository_id
                )
            )
            connection = (
                None
                if repository is None
                else await connections.get_source_control_connection(
                    project_id=project_id, connector_id=repository.connection_id
                )
            )
            if (
                project is None
                or repository is None
                or not repository.connected
                or connection is None
                or not connection.connected
                or connection.installation_id is None
            ):
                raise _operation_error(
                    "connector_disconnected",
                    "Reconnect GitHub to finish delivery disconnection",
                    "conflict",
                )
            return repository, connection

        try:
            loaded = await execute_in_action(self._container, load)
            if loaded is None:
                return False
            repository, connection = loaded
            assert connection.installation_id is not None
            for environment in ("development", "production"):
                for secret_name in _MANAGED_SECRET_NAMES:
                    await self._github.delete_deployment_environment_secret(
                        GitHubInstallation(connection.installation_id),
                        repository.slug.value,
                        environment,
                        secret_name,
                    )
        except HubApplicationError as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await _rearm(
                    self._container, HostingDeliveryDisconnectionRequested(project_id, revision)
                )
                return False
            await self._fail_delivery_disconnection(project_id, revision, _error_code(error.code))
            return False

        async def persist(action: AsyncContainer) -> bool:
            onboardings = await action.get(ProjectOnboardingRepository)
            current = await onboardings.get_for_update(project_id=project_id)
            if (
                current is None
                or current.stage is not ProjectOnboardingStage.DELIVERY_DISCONNECTING
                or current.revision != revision
            ):
                return False
            return cast(
                bool,
                await onboardings.save(
                    current.complete_delivery_disconnect(), expected_revision=revision
                ),
            )

        return await execute_in_action(self._container, persist)

    async def _fail_delivery_disconnection(
        self, project_id: UUID, revision: int, code: str
    ) -> None:
        async def fail(action: AsyncContainer) -> None:
            onboardings = await action.get(ProjectOnboardingRepository)
            current = await onboardings.get_for_update(project_id=project_id)
            if (
                current is not None
                and current.stage is ProjectOnboardingStage.DELIVERY_DISCONNECTING
                and current.revision == revision
            ):
                await onboardings.save(
                    current.fail_delivery_disconnect(error_code=code), expected_revision=revision
                )

        await execute_in_action(self._container, fail)
