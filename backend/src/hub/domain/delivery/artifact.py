"""Immutable OCI image artifact produced for one exact source and build configuration."""

import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.errors import DomainError

_IMAGE_PATH = re.compile(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*\Z")
_REGISTRY_HOST = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)"
    r"(?:\.(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?))*(?::([1-9][0-9]{0,4}))?\Z"
)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_ARCHITECTURE = re.compile(r"[a-z0-9_]{2,30}\Z")


def _aware(value: datetime, field: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError(f"Artifact {field} must be a timezone-aware datetime.")


@dataclass(frozen=True, slots=True)
class OciImageArtifact:
    id: UUID
    build_id: UUID
    project_id: UUID
    repository_id: UUID
    source_revision: SourceRevision
    configuration_digest: str
    architecture: str
    registry: str
    image_repository: str
    digest: str
    created_at: datetime

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (self.id, self.build_id, self.project_id, self.repository_id)
        ):
            raise DomainError("Artifact identities must be UUIDs.")
        if not isinstance(self.source_revision, SourceRevision):
            raise DomainError("Artifact source revision is invalid.")
        if not isinstance(self.configuration_digest, str) or not re.fullmatch(
            r"[0-9a-f]{64}", self.configuration_digest
        ):
            raise DomainError("Artifact build configuration digest is invalid.")
        if not isinstance(self.architecture, str) or not _ARCHITECTURE.fullmatch(self.architecture):
            raise DomainError("Artifact architecture is invalid.")
        registry_match = (
            _REGISTRY_HOST.fullmatch(self.registry)
            if isinstance(self.registry, str) and self.registry.isascii()
            else None
        )
        if (
            not isinstance(self.registry, str)
            or not registry_match
            or self.registry != self.registry.casefold()
            or len(self.registry) > 255
        ):
            raise DomainError("Artifact registry host is invalid.")
        if registry_match.group(1) is not None and int(registry_match.group(1)) > 65535:
            raise DomainError("Artifact registry port is invalid.")
        if (
            not isinstance(self.image_repository, str)
            or len(self.image_repository) > 512
            or not _IMAGE_PATH.fullmatch(self.image_repository)
        ):
            raise DomainError("Artifact image repository is invalid.")
        if not isinstance(self.digest, str) or not _DIGEST.fullmatch(self.digest):
            raise DomainError("Artifact must identify an immutable OCI digest.")
        _aware(self.created_at, "creation time")

    @property
    def image_reference(self) -> str:
        return f"{self.registry}/{self.image_repository}@{self.digest}"
