"""Durable customer hosting configuration execution messages."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

HOSTING_CONFIGURATION_PUBLICATION = "developers_hub.hosting.publish_configuration"
HOSTING_DELIVERY_CONFIGURATION = "developers_hub.hosting.configure_delivery"
HOSTING_DELIVERY_DISCONNECTION = "developers_hub.hosting.disconnect_delivery"


@dataclass(frozen=True, slots=True)
class HostingConfigurationPublicationRequested:
    project_id: UUID
    revision: int

    @property
    def topic(self) -> str:
        return HOSTING_CONFIGURATION_PUBLICATION

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL, f"developers-hub:hosting-publication:{self.project_id}:{self.revision}"
        )

    def payload(self) -> dict[str, object]:
        return {"project_id": str(self.project_id), "revision": self.revision}


@dataclass(frozen=True, slots=True)
class HostingDeliveryConfigurationRequested:
    project_id: UUID
    revision: int

    @property
    def topic(self) -> str:
        return HOSTING_DELIVERY_CONFIGURATION

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"developers-hub:hosting-delivery-configure:{self.project_id}:{self.revision}",
        )

    def payload(self) -> dict[str, object]:
        return {"project_id": str(self.project_id), "revision": self.revision}


@dataclass(frozen=True, slots=True)
class HostingDeliveryDisconnectionRequested:
    project_id: UUID
    revision: int

    @property
    def topic(self) -> str:
        return HOSTING_DELIVERY_DISCONNECTION

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"developers-hub:hosting-delivery-disconnect:{self.project_id}:{self.revision}",
        )

    def payload(self) -> dict[str, object]:
        return {"project_id": str(self.project_id), "revision": self.revision}
