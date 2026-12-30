"""Versioned source preparation and repository execution messages."""

from uuid import NAMESPACE_URL, UUID, uuid5

from ownlayer_contracts import ExecutionMessage

SOURCE_PREPARATION_TOPIC = "source.prepare.v1"
PRIVATE_REPOSITORY_CREATION_TOPIC = "repository.create.v1"
SOURCE_IMPORT_TOPIC = "source.import.v1"


def prepare_source(preparation_id: UUID, generation: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=SOURCE_PREPARATION_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:source-preparation:{preparation_id}:{generation}",
        ),
        payload={"preparation_id": str(preparation_id), "generation": generation},
    )


def create_private_repository(creation_id: UUID) -> ExecutionMessage:
    return ExecutionMessage(
        topic=PRIVATE_REPOSITORY_CREATION_TOPIC,
        message_id=uuid5(NAMESPACE_URL, f"developers-hub:private-repository:{creation_id}"),
        payload={"creation_id": str(creation_id)},
    )


def import_source(import_id: UUID) -> ExecutionMessage:
    return ExecutionMessage(
        topic=SOURCE_IMPORT_TOPIC,
        message_id=uuid5(NAMESPACE_URL, f"developers-hub:source-import:{import_id}"),
        payload={"import_id": str(import_id)},
    )
