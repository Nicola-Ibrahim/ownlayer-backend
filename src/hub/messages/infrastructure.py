"""Versioned resource and customer infrastructure execution messages."""

from uuid import NAMESPACE_URL, UUID, uuid5

from hub.messages import ExecutionMessage

RESOURCE_OPERATION_TOPIC = "resource.operation.execute.v1"
SERVER_VERIFY_TOPIC = "server.verify.v1"
SERVER_CONFIGURE_TOPIC = "server.configure.v1"
TERRAFORM_PLAN_TOPIC = "terraform.plan.v1"
TERRAFORM_APPLY_TOPIC = "terraform.apply.v1"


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


def verify_customer_server(operation_id: UUID, generation: int = 0) -> ExecutionMessage:
    return ExecutionMessage(
        topic=SERVER_VERIFY_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:vps-verification:{operation_id}:{generation}",
        ),
        payload={"operation_id": str(operation_id)},
    )


def configure_customer_server(operation_id: UUID, generation: int = 0) -> ExecutionMessage:
    return ExecutionMessage(
        topic=SERVER_CONFIGURE_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:vps-configuration:{operation_id}:{generation}",
        ),
        payload={"operation_id": str(operation_id)},
    )


def plan_customer_terraform(run_id: UUID, dispatch_generation: int) -> ExecutionMessage:
    return _terraform_message(run_id, "plan", dispatch_generation)


def apply_customer_terraform(run_id: UUID, dispatch_generation: int) -> ExecutionMessage:
    return _terraform_message(run_id, "apply", dispatch_generation)


def _terraform_message(run_id: UUID, stage: str, dispatch_generation: int) -> ExecutionMessage:
    topic = TERRAFORM_PLAN_TOPIC if stage == "plan" else TERRAFORM_APPLY_TOPIC
    return ExecutionMessage(
        topic=topic,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:terraform:{run_id}:{stage}:{dispatch_generation}",
        ),
        payload={"run_id": str(run_id)},
    )
