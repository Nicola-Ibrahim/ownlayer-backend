"""Revoke Hub-managed SSH secrets from customer-owned GitHub environments."""

from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.onboarding import HostingAccess
from hub.application.interfaces.source_control import (
    GitHubDeploymentEnvironmentProvider,
    GitHubInstallation,
    GitHubRepositoryAccess,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.source_control.connection import SourceControlProvider
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, command_handler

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


@command_handler(DisconnectDeliveryCommand, external_io=True)
class DisconnectDeliveryHandler:
    def __init__(
        self,
        hosting: HostingAccess,
        repository_access: GitHubRepositoryAccess,
        github: GitHubDeploymentEnvironmentProvider,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._hosting = hosting
        self._repository_access = repository_access
        self._github = github
        self._principal = principal

    async def execute(self, command: DisconnectDeliveryCommand) -> DisconnectDeliveryResult:
        prepared = await self._prepare(command)
        if prepared.already_disconnected:
            return _result(
                prepared.project_id,
                delivery_connected=False,
                onboarding_revision=prepared.onboarding_revision,
            )
        assert prepared.slug is not None and prepared.credential is not None
        for environment in ("development", "production"):
            for secret_name in _MANAGED_SECRET_NAMES:
                await self._github.delete_deployment_environment_secret(
                    prepared.credential, prepared.slug, environment, secret_name
                )
        result = _result(
            prepared.project_id,
            delivery_connected=False,
            onboarding_revision=prepared.onboarding_revision,
        )
        return await self._persist(command, result)

    async def _persist(
        self,
        command: DisconnectDeliveryCommand,
        result: DisconnectDeliveryResult,
    ) -> DisconnectDeliveryResult:
        if result.project_id != command.project_id or result.delivery_connected:
            raise HubApplicationError(
                "delivery_disconnection_changed",
                "Project delivery changed while management access was revoked",
                kind="conflict",
            )
        onboarding = (await self._hosting.get_configuration_context(command.project_id)).onboarding
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        if onboarding.stage is ProjectOnboardingStage.CONFIGURATION_ACCEPTED:
            if onboarding.revision != result.onboarding_revision:
                raise _changed()
            return result
        if (
            onboarding.stage is not ProjectOnboardingStage.DELIVERY_DISCONNECTING
            or onboarding.revision != result.onboarding_revision
        ):
            raise _changed()
        try:
            disconnected = onboarding.complete_delivery_disconnect()
        except DomainError as error:
            raise _changed() from error
        if not await self._hosting.save_onboarding(
            disconnected,
            expected_revision=onboarding.revision,
            principal=self._principal,
            operation=command,
        ):
            raise _changed()
        return result.model_copy(update={"onboarding_revision": disconnected.revision})

    async def _prepare(self, command: DisconnectDeliveryCommand) -> _PreparedDeliveryDisconnection:
        context = await self._hosting.get_configuration_context(command.project_id)
        project = context.project
        onboarding = context.onboarding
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
        service = context.service
        if service is None:
            raise HubApplicationError(
                "service_not_found", "Service was not found", kind="not_found"
            )
        repository = context.repository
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
        access = await self._repository_access.get_repository_provider_access(
            project_id=project.id,
            repository_id=repository.id,
        )
        disconnecting = onboarding.begin_delivery_disconnect()
        if disconnecting is not onboarding and not await self._hosting.save_onboarding(
            disconnecting,
            expected_revision=onboarding.revision,
            principal=self._principal,
            operation=command,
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
