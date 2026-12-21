"""Build and deployment execution message contracts."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

from hub.domain.delivery.build import BuildExecutionStrategy
from hub.domain.delivery.deployment import DeploymentExecutionStrategy

BUILD_EXECUTION = "developers_hub.delivery.process_build"
CUSTOMER_BUILD_EXECUTION = "developers_hub.delivery.process_customer_build"
CUSTOMER_BUILD_CANCELLATION = "developers_hub.delivery.cancel_customer_build"
DEPLOYMENT_EXECUTION = "developers_hub.delivery.process_deployment"
CUSTOMER_DEPLOYMENT_EXECUTION = "developers_hub.delivery.process_customer_deployment"
BUILD_RECOVERY = "developers_hub.delivery.recover_builds"
DEPLOYMENT_RECOVERY = "developers_hub.delivery.recover_deployments"
PREVIEW_DEPLOYMENT_RECOVERY = "developers_hub.environments.recover_preview_deployments"


@dataclass(frozen=True, slots=True)
class BuildExecutionRequested:
    build_id: UUID
    generation: int
    strategy: BuildExecutionStrategy
    version: int | None = None

    @property
    def topic(self) -> str:
        return (
            CUSTOMER_BUILD_EXECUTION
            if self.strategy is BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            else BUILD_EXECUTION
        )

    @property
    def message_id(self) -> UUID:
        if self.version is not None:
            return uuid5(
                NAMESPACE_URL,
                f"developers-hub:customer-build-observation:{self.build_id}:{self.generation}:{self.version}",
            )
        return uuid5(NAMESPACE_URL, f"developers-hub:build:{self.build_id}:{self.generation}")

    def payload(self) -> dict[str, object]:
        payload: dict[str, object] = {"build_id": str(self.build_id), "generation": self.generation}
        if self.version is not None:
            payload["version"] = self.version
        return payload


@dataclass(frozen=True, slots=True)
class CustomerBuildCancellationRequested:
    build_id: UUID
    generation: int

    @property
    def topic(self) -> str:
        return CUSTOMER_BUILD_CANCELLATION

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"developers-hub:customer-build-cancel:{self.build_id}:{self.generation}",
        )

    def payload(self) -> dict[str, object]:
        return {"build_id": str(self.build_id), "generation": self.generation}


@dataclass(frozen=True, slots=True)
class DeploymentExecutionRequested:
    deployment_id: UUID
    generation: int
    strategy: DeploymentExecutionStrategy
    version: int | None = None

    @property
    def topic(self) -> str:
        return (
            CUSTOMER_DEPLOYMENT_EXECUTION
            if self.strategy is DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            else DEPLOYMENT_EXECUTION
        )

    @property
    def message_id(self) -> UUID:
        if self.version is not None:
            return uuid5(
                NAMESPACE_URL,
                f"developers-hub:customer-deployment-observation:{self.deployment_id}:{self.generation}:{self.version}",
            )
        return uuid5(
            NAMESPACE_URL, f"developers-hub:deployment:{self.deployment_id}:{self.generation}"
        )

    def payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "deployment_id": str(self.deployment_id),
            "generation": self.generation,
        }
        if self.version is not None:
            payload["version"] = self.version
        return payload
