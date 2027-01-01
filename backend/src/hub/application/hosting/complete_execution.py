"""Apply versioned hosting provider observations to accepted onboarding state."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import (
    ProjectOnboarding,
    ProjectOnboardingStage,
)
from ownlayer_contracts.hosting import (
    HostingConfigurationPublicationResultMessage,
    HostingExecutionResultMessage,
)


class HostingExecutionApplied(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    applied: bool


class CompleteHostingConfigurationPublicationCommand(BaseModel, Command[HostingExecutionApplied]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="hosting.configuration.publication.result", mode="internal"
    )

    message: HostingConfigurationPublicationResultMessage


class CompleteHostingDeliveryConfigurationCommand(BaseModel, Command[HostingExecutionApplied]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="hosting.delivery.configuration.result", mode="internal"
    )

    message: HostingExecutionResultMessage


class CompleteHostingDeliveryDisconnectionCommand(BaseModel, Command[HostingExecutionApplied]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="hosting.delivery.disconnection.result", mode="internal"
    )

    message: HostingExecutionResultMessage


@command_handler(CompleteHostingConfigurationPublicationCommand)
class CompleteHostingConfigurationPublicationHandler:
    def __init__(self, onboardings: ProjectOnboardingRepository) -> None:
        self._onboardings = onboardings

    async def execute(
        self, command: CompleteHostingConfigurationPublicationCommand
    ) -> HostingExecutionApplied:
        message = command.message
        current = await self._required(message.project_id)
        if current.revision != message.revision:
            if _same_publication_result(current, message):
                return HostingExecutionApplied(applied=False)
            raise _stale_result()
        if current.stage is not ProjectOnboardingStage.CONFIGURATION_PUBLISHING:
            raise _stale_result()
        if message.outcome == "succeeded":
            assert message.pull_request_number is not None
            assert message.branch is not None
            assert message.pull_request_url is not None
            assert message.head_commit_sha is not None
            updated = current.propose_configuration(
                pull_request_number=message.pull_request_number,
                branch=message.branch,
                pull_request_url=message.pull_request_url,
                head_commit_sha=message.head_commit_sha,
            )
        else:
            updated = current.fail_configuration_publication(
                error_code=message.error_code or "provider_failure"
            )
        if not await self._onboardings.save(updated, expected_revision=current.revision):
            raise _stale_result()
        return HostingExecutionApplied(applied=True)

    async def _required(self, project_id: UUID) -> ProjectOnboarding:
        onboarding = await self._onboardings.get_for_update(project_id=project_id)
        if onboarding is None:
            raise HubApplicationError(
                "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
            )
        return onboarding


@command_handler(CompleteHostingDeliveryConfigurationCommand)
class CompleteHostingDeliveryConfigurationHandler:
    def __init__(self, onboardings: ProjectOnboardingRepository) -> None:
        self._onboardings = onboardings

    async def execute(
        self, command: CompleteHostingDeliveryConfigurationCommand
    ) -> HostingExecutionApplied:
        return await _apply_delivery_result(
            self._onboardings,
            command.message,
            stage=ProjectOnboardingStage.DELIVERY_CONFIGURING,
        )


@command_handler(CompleteHostingDeliveryDisconnectionCommand)
class CompleteHostingDeliveryDisconnectionHandler:
    def __init__(self, onboardings: ProjectOnboardingRepository) -> None:
        self._onboardings = onboardings

    async def execute(
        self, command: CompleteHostingDeliveryDisconnectionCommand
    ) -> HostingExecutionApplied:
        return await _apply_delivery_result(
            self._onboardings,
            command.message,
            stage=ProjectOnboardingStage.DELIVERY_DISCONNECTING,
        )


async def _apply_delivery_result(
    onboardings: ProjectOnboardingRepository,
    message: HostingExecutionResultMessage,
    *,
    stage: ProjectOnboardingStage,
) -> HostingExecutionApplied:
    onboarding = await onboardings.get_for_update(project_id=message.project_id)
    if onboarding is None:
        raise HubApplicationError(
            "project_onboarding_not_found", "Project onboarding was not found", kind="not_found"
        )
    if onboarding.revision != message.revision:
        if _same_delivery_result(onboarding, message, stage):
            return HostingExecutionApplied(applied=False)
        raise _stale_result()
    if onboarding.stage is not stage:
        raise _stale_result()
    if stage is ProjectOnboardingStage.DELIVERY_CONFIGURING:
        updated = (
            onboarding.complete_delivery_configuration()
            if message.outcome == "succeeded"
            else onboarding.fail_delivery_configuration(
                error_code=message.error_code or "provider_failure"
            )
        )
    else:
        updated = (
            onboarding.complete_delivery_disconnect()
            if message.outcome == "succeeded"
            else onboarding.fail_delivery_disconnect(
                error_code=message.error_code or "provider_failure"
            )
        )
    if not await onboardings.save(updated, expected_revision=onboarding.revision):
        raise _stale_result()
    return HostingExecutionApplied(applied=True)


def _failed_stage(stage: ProjectOnboardingStage) -> ProjectOnboardingStage:
    if stage is ProjectOnboardingStage.DELIVERY_CONFIGURING:
        return ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED
    return ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED


def _same_delivery_result(
    onboarding: ProjectOnboarding,
    message: HostingExecutionResultMessage,
    stage: ProjectOnboardingStage,
) -> bool:
    if onboarding.revision != message.revision + 1:
        return False
    if message.outcome == "failed":
        return (
            onboarding.stage is _failed_stage(stage)
            and onboarding.failure_code == message.error_code
        )
    success_stage = (
        ProjectOnboardingStage.DELIVERY_CONFIGURED
        if stage is ProjectOnboardingStage.DELIVERY_CONFIGURING
        else ProjectOnboardingStage.CONFIGURATION_ACCEPTED
    )
    return onboarding.stage is success_stage


def _same_publication_result(
    onboarding: ProjectOnboarding,
    message: HostingConfigurationPublicationResultMessage,
) -> bool:
    if onboarding.revision != message.revision + 1:
        return False
    if message.outcome == "succeeded":
        return bool(
            onboarding.stage is ProjectOnboardingStage.CONFIGURATION_PROPOSED
            and onboarding.configuration_pull_request_number == message.pull_request_number
            and onboarding.configuration_branch == message.branch
            and onboarding.configuration_pull_request_url == message.pull_request_url
            and onboarding.configuration_head_commit_sha == message.head_commit_sha
        )
    return bool(
        onboarding.stage is ProjectOnboardingStage.CONFIGURATION_PUBLICATION_FAILED
        and onboarding.failure_code == message.error_code
    )


def _stale_result() -> HubApplicationError:
    return HubApplicationError(
        "hosting_execution_result_stale",
        "Hosting execution result no longer matches accepted onboarding state",
        kind="conflict",
    )
