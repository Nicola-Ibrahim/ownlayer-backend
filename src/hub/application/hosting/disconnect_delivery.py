"""Revoke Hub-managed SSH secrets from customer-owned GitHub environments."""

from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubDeploymentEnvironmentProvider,
    GitHubInstallation,
    SourceControlQueries,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.queries import (
    get_repository_provider_access,
)
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.source_control.connection import SourceControlProvider
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result

_MANAGED_SECRET_NAMES = (
    "DEPLOYMENT_ENDPOINT_URL",
    "DEPLOY_SSH_HOST",
    "DEPLOY_SSH_PORT",
    "DEPLOY_SSH_USER",
    "DEPLOY_SSH_PRIVATE_KEY",
    "DEPLOY_SSH_HOST_KEY_FINGERPRINT",
)


class DisconnectDeliveryResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    delivery_connected: bool
    onboarding_revision: int = Field(ge=0)


class DisconnectDeliveryCommand(BaseModel, Command[DisconnectDeliveryResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.delivery.disconnect", resource="project_onboarding"
    )

    project_id: UUID


@dataclass(frozen=True, slots=True)
class _PreparedDeliveryDisconnection:
    project_id: UUID
    onboarding_revision: int
    slug: str | None = None
    credential: GitHubInstallation | None = None
    already_disconnected: bool = False


@command_handler(DisconnectDeliveryCommand, staged=True, persists_result=True)
class DisconnectDeliveryHandler:
    def __init__(
        self,
        projects: ProjectRepository,
        onboardings: ProjectOnboardingRepository,
        services: ServiceRepository,
        integrations: ConnectedRepositoryRepository,
        source_control_queries: SourceControlQueries,
        github: GitHubDeploymentEnvironmentProvider,
    ) -> None:
        self._projects = projects
        self._onboardings = onboardings
        self._services = services
        self._integrations = integrations
        self._source_control_queries = source_control_queries
        self._github = github

    async def prepare(
        self, command: DisconnectDeliveryCommand
    ) -> DeferredExecution[DisconnectDeliveryResult]:
        prepared = await self._prepare(command)
        if prepared.already_disconnected:

            async def no_op() -> DisconnectDeliveryResult:
                return _result(
                    prepared.project_id,
                    delivery_connected=False,
                    onboarding_revision=prepared.onboarding_revision,
                )

            return no_op

        github = self._github

        async def remove_managed_secrets() -> DisconnectDeliveryResult:
            assert prepared.slug is not None and prepared.credential is not None
            for environment in ("development", "production"):
                for secret_name in _MANAGED_SECRET_NAMES:
                    await github.delete_deployment_environment_secret(
                        prepared.credential, prepared.slug, environment, secret_name
                    )
            return _result(
                prepared.project_id,
                delivery_connected=False,
                onboarding_revision=prepared.onboarding_revision,
            )

        return remove_managed_secrets

    async def persist(
        self,
        command: DisconnectDeliveryCommand,
        result: DisconnectDeliveryResult,
    ) -> Result[DisconnectDeliveryResult]:
        if result.project_id != command.project_id or result.delivery_connected:
            raise HubApplicationError(
                "delivery_disconnection_changed",
                "Project delivery changed while management access was revoked",
                kind="conflict",
            )
        onboarding = await self._onboardings.get_for_update(project_id=command.project_id)
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        if onboarding.stage is ProjectOnboardingStage.CONFIGURATION_ACCEPTED:
            if onboarding.revision != result.onboarding_revision:
                raise _changed()
            return Result.ok(result)
        if (
            onboarding.stage is not ProjectOnboardingStage.DELIVERY_DISCONNECTING
            or onboarding.revision != result.onboarding_revision
        ):
            raise _changed()
        try:
            disconnected = onboarding.complete_delivery_disconnect()
        except DomainError as error:
            raise _changed() from error
        if not await self._onboardings.save(disconnected, expected_revision=onboarding.revision):
            raise _changed()
        return Result.ok(result.model_copy(update={"onboarding_revision": disconnected.revision}))

    async def _prepare(self, command: DisconnectDeliveryCommand) -> _PreparedDeliveryDisconnection:
        project = await self._projects.get(command.project_id)
        onboarding = await self._onboardings.get_for_update(project_id=command.project_id)
        if project is None:
            raise HubApplicationError(
                "project_not_found", "Project was not found", kind="not_found"
            )
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        if onboarding.stage is ProjectOnboardingStage.CONFIGURATION_ACCEPTED:
            return _PreparedDeliveryDisconnection(
                project_id=command.project_id,
                onboarding_revision=onboarding.revision,
                already_disconnected=True,
            )
        if (
            onboarding.stage
            not in {
                ProjectOnboardingStage.DELIVERY_CONFIGURED,
                ProjectOnboardingStage.DELIVERY_DISCONNECTING,
            }
            or onboarding.parameters is None
        ):
            raise HubApplicationError(
                "delivery_not_configured",
                "Configured customer delivery is required before disconnection",
                kind="conflict",
            )
        service = await self._services.get(
            project_id=command.project_id,
            service_id=onboarding.parameters.service_id,
        )
        if service is None:
            raise HubApplicationError(
                "service_not_found", "Service was not found", kind="not_found"
            )
        repository = await self._integrations.get_repository_state(
            project_id=project.id,
            repository_id=service.source_repository_id,
        )
        if (
            repository is None
            or not repository.connected
            or repository.provider is not SourceControlProvider.GITHUB
        ):
            raise HubApplicationError(
                "github_repository_required",
                "Reconnect the configured GitHub repository to revoke deployment secrets",
                kind="unavailable",
            )
        access = await get_repository_provider_access(
            self._source_control_queries,
            project_id=project.id,
            repository_id=repository.id,
        )
        disconnecting = onboarding.begin_delivery_disconnect()
        if disconnecting is not onboarding and not await self._onboardings.save(
            disconnecting, expected_revision=onboarding.revision
        ):
            raise _changed()
        return _PreparedDeliveryDisconnection(
            project_id=command.project_id,
            onboarding_revision=disconnecting.revision,
            slug=access.slug,
            credential=access.installation,
        )


def _result(
    project_id: UUID, *, delivery_connected: bool, onboarding_revision: int
) -> DisconnectDeliveryResult:
    return DisconnectDeliveryResult(
        project_id=project_id,
        delivery_connected=delivery_connected,
        onboarding_revision=onboarding_revision,
    )


def _changed() -> HubApplicationError:
    return HubApplicationError(
        "delivery_disconnection_changed",
        "Project delivery changed while management access was revoked",
        kind="conflict",
    )
