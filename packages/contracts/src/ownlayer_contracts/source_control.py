"""Versioned source-control execution and result messages."""

from datetime import datetime
from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import (
    Base64Bytes,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from ownlayer_contracts import ExecutionMessage

SOURCE_PREPARATION_TOPIC = "source.prepare.v1"
PRIVATE_REPOSITORY_CREATION_TOPIC = "repository.create.v1"
SOURCE_IMPORT_TOPIC = "source.import.v1"
PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC = "repository.create.result.v1"
SOURCE_IMPORT_RESULT_TOPIC = "source.import.result.v1"
SOURCE_PREPARATION_RESULT_TOPIC = "source.prepare.result.v1"


class SourceControlExecutionContextRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    operation_id: UUID


class SourcePreparationExecutionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    preparation_id: UUID
    generation: int = Field(ge=1)
    project_id: UUID


class GitHubInstallationContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    installation_id: int = Field(ge=1)


class PrivateRepositoryCreationExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    creation_id: UUID
    project_id: UUID
    connector_id: UUID
    installation_id: int = Field(ge=1)
    account_login: str = Field(min_length=1, max_length=255)
    github_user_id: int = Field(ge=1)
    github_user_login: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=290)


class SourceImportExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    import_id: UUID
    project_id: UUID
    connector_id: UUID
    installation_id: int = Field(ge=1)
    account_login: str = Field(min_length=1, max_length=255)
    github_user_id: int = Field(ge=1)
    github_user_login: str = Field(min_length=1, max_length=255)
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    repository_name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=200)
    archive: Base64Bytes = Field(repr=False)


class SourceImportFileReview(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    warnings: tuple[str, ...] = Field(max_length=32)


class SourceImportReviewRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    import_id: UUID
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    files: tuple[SourceImportFileReview, ...] = Field(min_length=1, max_length=20_000)

    @model_validator(mode="after")
    def paths_are_unique(self) -> Self:
        if len({item.path for item in self.files}) != len(self.files):
            raise ValueError("Source import review paths must be unique")
        return self


class SourceImportReviewResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    paths: tuple[str, ...] = Field(min_length=1, max_length=20_000)


class SourcePreparationExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    preparation_id: UUID
    generation: int = Field(ge=1)
    project_id: UUID
    repository_id: UUID
    installation_id: int = Field(ge=1)
    repository_slug: str = Field(min_length=3, max_length=201)
    requested_ref: str = Field(min_length=1, max_length=255)
    application_module: str | None = Field(default=None, max_length=255)
    dependency_manifest_path: str | None = Field(default=None, max_length=255)


class _StrictMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


class SourcePreparationObservation(_StrictMessage):
    """Provider-independent inspection facts returned by the Worker."""

    commit_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expanded_size_bytes: int = Field(ge=0)
    application_type: Literal["fastapi", "unsupported", "unknown", "ambiguous"]
    detected_frameworks: tuple[str, ...] = Field(max_length=32)
    dockerfile_paths: tuple[str, ...] = Field(max_length=50)
    dependency_manifest_paths: tuple[str, ...] = Field(max_length=50)
    ci_workflow_paths: tuple[str, ...] = Field(max_length=50)
    deployment_configuration_paths: tuple[str, ...] = Field(max_length=50)
    warnings: tuple[str, ...] = Field(max_length=32)
    path_lists_truncated: bool
    manifest_scan_limited: bool
    application_module: str | None
    dependency_manifest_path: str | None

    @model_validator(mode="after")
    def paths_and_application_module_match(self) -> Self:
        path_values = (
            *self.dockerfile_paths,
            *self.dependency_manifest_paths,
            *self.ci_workflow_paths,
            *self.deployment_configuration_paths,
            *self.warnings,
        )
        if any(not value or len(value) > 1024 for value in path_values):
            raise ValueError("Source inspection contains an invalid path or warning")
        if (
            self.dependency_manifest_path is not None
            and self.dependency_manifest_path not in self.dependency_manifest_paths
        ):
            raise ValueError("Selected dependency manifest was not inspected")
        if self.application_module is not None and len(self.application_module) > 255:
            raise ValueError("Detected application module is invalid")
        return self


class PrivateRepositoryCreationResultMessage(_StrictMessage):
    creation_id: UUID
    outcome: Literal["succeeded", "failed"]
    occurred_at: datetime
    provider_repository_id: str | None = None
    slug: str | None = None
    web_url: str | None = None
    default_branch: str | None = None
    error_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")

    @field_validator("occurred_at")
    @classmethod
    def timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Result timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def fields_match_outcome(self) -> Self:
        provider_fields = (
            self.provider_repository_id,
            self.slug,
            self.web_url,
            self.default_branch,
        )
        if self.outcome == "succeeded":
            if not all(provider_fields) or self.error_code is not None:
                raise ValueError("Successful repository creation requires provider details")
        elif self.error_code is None or any(item is not None for item in provider_fields):
            raise ValueError("Failed repository creation requires only an error code")
        return self


class SourceImportResultMessage(_StrictMessage):
    import_id: UUID
    outcome: Literal["succeeded", "failed"]
    occurred_at: datetime
    provider_repository_id: str | None = None
    slug: str | None = None
    web_url: str | None = None
    default_branch: str | None = None
    error_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")

    @field_validator("occurred_at")
    @classmethod
    def timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Result timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def fields_match_outcome(self) -> Self:
        provider_fields = (
            self.provider_repository_id,
            self.slug,
            self.web_url,
            self.default_branch,
        )
        if self.outcome == "succeeded":
            if not all(provider_fields) or self.error_code is not None:
                raise ValueError("Successful source import requires provider details")
        elif self.error_code is None or any(item is not None for item in provider_fields):
            raise ValueError("Failed source import requires only an error code")
        return self


class SourcePreparationResultMessage(_StrictMessage):
    preparation_id: UUID
    project_id: UUID
    generation: int = Field(ge=1)
    outcome: Literal["succeeded", "failed"]
    occurred_at: datetime
    inspection: SourcePreparationObservation | None = None
    error_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")
    retryable: bool = False

    @field_validator("occurred_at")
    @classmethod
    def timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Result timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def fields_match_outcome(self) -> Self:
        if (self.outcome == "succeeded") != (self.inspection is not None):
            raise ValueError("Source preparation outcome and inspection do not match")
        if (self.outcome == "failed") != (self.error_code is not None):
            raise ValueError("Source preparation outcome and failure code do not match")
        if self.outcome == "succeeded" and self.retryable:
            raise ValueError("Successful source preparation cannot be retryable")
        return self


def prepare_source(preparation_id: UUID, generation: int, project_id: UUID) -> ExecutionMessage:
    return ExecutionMessage(
        topic=SOURCE_PREPARATION_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:source-preparation:{preparation_id}:{generation}",
        ),
        payload={
            "preparation_id": str(preparation_id),
            "generation": generation,
            "project_id": str(project_id),
        },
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


def source_control_result(topic: str, operation_id: UUID, generation: int = 1) -> ExecutionMessage:
    result_topics = {
        PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC,
        SOURCE_IMPORT_RESULT_TOPIC,
        SOURCE_PREPARATION_RESULT_TOPIC,
    }
    if topic not in result_topics or generation < 1:
        raise ValueError("Source-control result identity is invalid")
    return ExecutionMessage(
        topic=topic,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:source-control-result:{topic}:{operation_id}:{generation}",
        ),
        payload={"operation_id": str(operation_id), "generation": generation},
    )


def private_repository_creation_result(
    message: PrivateRepositoryCreationResultMessage,
) -> ExecutionMessage:
    return _result_message(
        PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC, message.creation_id, 1, message
    )


def source_import_result(message: SourceImportResultMessage) -> ExecutionMessage:
    return _result_message(SOURCE_IMPORT_RESULT_TOPIC, message.import_id, 1, message)


def source_preparation_result(message: SourcePreparationResultMessage) -> ExecutionMessage:
    return _result_message(
        SOURCE_PREPARATION_RESULT_TOPIC,
        message.preparation_id,
        message.generation,
        message,
    )


def _result_message(
    topic: str,
    operation_id: UUID,
    generation: int,
    message: BaseModel,
) -> ExecutionMessage:
    return ExecutionMessage(
        topic=topic,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:source-control-result:{topic}:{operation_id}:{generation}",
        ),
        payload=message.model_dump(mode="json"),
    )
