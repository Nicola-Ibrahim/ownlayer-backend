"""Versioned hosting execution messages."""

from uuid import NAMESPACE_URL, UUID, uuid5

from ownlayer_contracts import ExecutionMessage

HOSTING_CONFIGURATION_PUBLISH_TOPIC = "hosting.configuration.publish.v1"
HOSTING_DELIVERY_CONFIGURE_TOPIC = "hosting.delivery.configure.v1"
HOSTING_DELIVERY_DISCONNECT_TOPIC = "hosting.delivery.disconnect.v1"


def publish_hosting_configuration(project_id: UUID, revision: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=HOSTING_CONFIGURATION_PUBLISH_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL, f"developers-hub:hosting-publication:{project_id}:{revision}"
        ),
        payload={"project_id": str(project_id), "revision": revision},
    )


def configure_hosting_delivery(project_id: UUID, revision: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=HOSTING_DELIVERY_CONFIGURE_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:hosting-delivery-configure:{project_id}:{revision}",
        ),
        payload={"project_id": str(project_id), "revision": revision},
    )


def disconnect_hosting_delivery(project_id: UUID, revision: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=HOSTING_DELIVERY_DISCONNECT_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:hosting-delivery-disconnect:{project_id}:{revision}",
        ),
        payload={"project_id": str(project_id), "revision": revision},
    )
