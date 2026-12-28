"""Resource provisioning message contracts."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

RESOURCE_OPERATION = "devops_platform.resources.process_operation"
RESOURCE_OPERATION_RECOVERY = "devops_platform.resources.recover_operations"
RESOURCE_PROVIDER_RECONCILIATION = "devops_platform.resources.reconcile_provider_state"
EXPIRED_RESOURCE_SWEEP = "devops_platform.resources.sweep_expired"


@dataclass(frozen=True, slots=True)
class ResourceOperationRequested:
    operation_id: UUID
    attempt: int = 0

    def __post_init__(self) -> None:
        if isinstance(self.attempt, bool) or not isinstance(self.attempt, int) or self.attempt < 0:
            raise ValueError("Resource operation attempt must be a non-negative integer")

    @property
    def topic(self) -> str:
        return RESOURCE_OPERATION

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"developers-hub:resource-operation:{self.operation_id}:{self.attempt}",
        )

    def payload(self) -> dict[str, str]:
        return {"operation_id": str(self.operation_id)}
