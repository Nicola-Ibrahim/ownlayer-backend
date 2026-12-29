"""The last verified release serving a persistent service environment."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from hub.domain.errors import DomainError


@dataclass(frozen=True, slots=True)
class ActiveServiceRelease:
    project_id: UUID
    service_id: UUID
    environment_id: UUID
    deployment_id: UUID
    activated_at: datetime
    accepted_at: datetime

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (
                self.project_id,
                self.service_id,
                self.environment_id,
                self.deployment_id,
            )
        ):
            raise DomainError("Active release identities are invalid.")
        if (
            not isinstance(self.activated_at, datetime)
            or self.activated_at.tzinfo is None
            or self.activated_at.utcoffset() is None
            or not isinstance(self.accepted_at, datetime)
            or self.accepted_at.tzinfo is None
            or self.accepted_at.utcoffset() is None
        ):
            raise DomainError("Active release timestamps must be timezone aware.")

    @classmethod
    def verify(
        cls, *, deployment: ApplicationDeployment, service_id: UUID
    ) -> "ActiveServiceRelease":
        if (
            not isinstance(deployment, ApplicationDeployment)
            or deployment.status is not ApplicationDeploymentStatus.READY
            or deployment.execution_strategy
            is not ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            or deployment.project_environment_id is None
            or deployment.ready_at is None
        ):
            raise DomainError("Only a verified persistent customer deployment can be active.")
        return cls(
            project_id=deployment.project_id,
            service_id=service_id,
            environment_id=deployment.project_environment_id,
            deployment_id=deployment.id,
            activated_at=deployment.ready_at,
            accepted_at=deployment.created_at,
        )

    def supersedes(self, current: "ActiveServiceRelease | None") -> bool:
        """Only a deployment accepted later may replace the active release."""
        if current is None:
            return True
        if not isinstance(current, ActiveServiceRelease):
            raise DomainError("Current active release is invalid.")
        if (
            self.project_id != current.project_id
            or self.service_id != current.service_id
            or self.environment_id != current.environment_id
        ):
            raise DomainError("Active releases belong to different service environments.")
        return self.accepted_at > current.accepted_at
