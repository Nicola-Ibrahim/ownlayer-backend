"""Apply a Worker deployment completion to accepted onboarding state."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.domain.errors import DomainError
from ownlayer_contracts.delivery import ProductionDeploymentCompletedResultMessage


class CompleteProductionDeploymentCommand(BaseModel, Command[None]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="hosting.production_deployment.result", mode="internal"
    )

    message: ProductionDeploymentCompletedResultMessage


@command_handler(CompleteProductionDeploymentCommand)
class CompleteProductionDeploymentHandler:
    def __init__(self, onboardings: ProjectOnboardingRepository) -> None:
        self._onboardings = onboardings

    async def execute(self, command: CompleteProductionDeploymentCommand) -> None:
        message = command.message
        onboarding = await self._onboardings.get_for_update(project_id=message.project_id)
        if onboarding is None or onboarding.completed_at is not None:
            return
        try:
            completed = onboarding.record_production_deployment(
                deployment_id=message.deployment_id,
                environment_id=message.environment_id,
                completed_at=message.completed_at,
            )
        except DomainError:
            return
        if completed != onboarding and not await self._onboardings.save(
            completed, expected_revision=onboarding.revision
        ):
            return
