"""Customer-owned infrastructure execution message contracts."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import NAMESPACE_URL, UUID, uuid5

CUSTOMER_VPS_VERIFICATION = "developers_hub.infrastructure.verify_server"
CUSTOMER_VPS_CONFIGURATION = "developers_hub.infrastructure.configure_server"
CUSTOMER_TERRAFORM_PLAN = "developers_hub.infrastructure.terraform_plan"
CUSTOMER_TERRAFORM_APPLY = "developers_hub.infrastructure.terraform_apply"
SERVER_VERIFICATION_RECOVERY = "developers_hub.infrastructure.recover_server_verifications"
SERVER_CONFIGURATION_RECOVERY = "developers_hub.infrastructure.recover_server_configurations"
TERRAFORM_RUN_RECOVERY = "developers_hub.infrastructure.recover_terraform_runs"


class TerraformExecutionStage(StrEnum):
    PLAN = "plan"
    APPLY = "apply"


@dataclass(frozen=True, slots=True)
class ServerVerificationRequested:
    operation_id: UUID
    generation: int = 0

    @property
    def topic(self) -> str:
        return CUSTOMER_VPS_VERIFICATION

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"developers-hub:vps-verification:{self.operation_id}:{self.generation}",
        )

    def payload(self) -> dict[str, str]:
        return {"operation_id": str(self.operation_id)}


@dataclass(frozen=True, slots=True)
class ServerConfigurationRequested:
    operation_id: UUID
    generation: int = 0

    @property
    def topic(self) -> str:
        return CUSTOMER_VPS_CONFIGURATION

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"developers-hub:vps-configuration:{self.operation_id}:{self.generation}",
        )

    def payload(self) -> dict[str, str]:
        return {"operation_id": str(self.operation_id)}


@dataclass(frozen=True, slots=True)
class TerraformRunRequested:
    run_id: UUID
    stage: TerraformExecutionStage
    dispatch_generation: int

    @property
    def topic(self) -> str:
        return (
            CUSTOMER_TERRAFORM_PLAN
            if self.stage is TerraformExecutionStage.PLAN
            else CUSTOMER_TERRAFORM_APPLY
        )

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"developers-hub:terraform:{self.run_id}:{self.stage.value}:{self.dispatch_generation}",
        )

    def payload(self) -> dict[str, str]:
        return {"run_id": str(self.run_id)}
