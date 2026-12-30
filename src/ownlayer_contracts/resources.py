"""Versioned resource execution messages."""

from uuid import NAMESPACE_URL, UUID, uuid5

from ownlayer_contracts import ExecutionMessage

RESOURCE_OPERATION_TOPIC = "resource.operation.execute.v1"


def resource_operation(operation_id: UUID, attempt: int = 0) -> ExecutionMessage:
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
        raise ValueError("Resource operation attempt must be a non-negative integer")
    return ExecutionMessage(
        topic=RESOURCE_OPERATION_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:resource-operation:{operation_id}:{attempt}",
        ),
        payload={"operation_id": str(operation_id)},
    )
