"""Repository source preparation message contracts."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

SOURCE_PREPARATION_EXECUTION = "ownlayer.source_control.prepare_repository_source"
SOURCE_PREPARATION_RECOVERY = "ownlayer.source_control.recover_source_preparations"
PRIVATE_REPOSITORY_CREATION = "developers_hub.source_control.create_private_repository"
SOURCE_IMPORT_EXECUTION = "developers_hub.source_control.publish_source_import"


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


@dataclass(frozen=True, slots=True)
class PrivateRepositoryCreationRequested:
    creation_id: UUID

    @property
    def topic(self) -> str:
        return PRIVATE_REPOSITORY_CREATION

    @property
    def message_id(self) -> UUID:
        return uuid5(NAMESPACE_URL, f"developers-hub:private-repository:{self.creation_id}")

    def payload(self) -> dict[str, str]:
        return {"creation_id": str(self.creation_id)}


@dataclass(frozen=True, slots=True)
class SourceImportRequested:
    import_id: UUID

    @property
    def topic(self) -> str:
        return SOURCE_IMPORT_EXECUTION

    @property
    def message_id(self) -> UUID:
        return uuid5(NAMESPACE_URL, f"developers-hub:source-import:{self.import_id}")

    def payload(self) -> dict[str, str]:
        return {"import_id": str(self.import_id)}
