"""Repository source preparation message contracts."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

SOURCE_PREPARATION_EXECUTION = "ownlayer.source_control.prepare_repository_source"
SOURCE_PREPARATION_RECOVERY = "ownlayer.source_control.recover_source_preparations"


@dataclass(frozen=True, slots=True)
class SourcePreparationRequested:
    preparation_id: UUID
    generation: int

    @property
    def topic(self) -> str:
        return SOURCE_PREPARATION_EXECUTION

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"ownlayer:source-preparation:{self.preparation_id}:{self.generation}",
        )

    def payload(self) -> dict[str, object]:
        return {"preparation_id": str(self.preparation_id), "generation": self.generation}
