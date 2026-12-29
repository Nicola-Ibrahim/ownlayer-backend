"""Bounded archive inspection values and port shared by Hub and Worker."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

__all__ = [
    "SourceArchiveContent",
    "SourceArchiveFile",
    "SourceArchiveInspection",
    "SourceArchiveWarning",
]

SourceArchiveWarning = Literal[
    "environment_file",
    "private_key_or_certificate",
    "database_or_dump_file",
    "credential_named_file",
    "local_development_artifact",
    "repository_metadata",
    "ci_workflow",
]


@dataclass(frozen=True, slots=True)
class SourceArchiveFile:
    path: str
    size_bytes: int
    sha256: str
    warnings: tuple[SourceArchiveWarning, ...]


@dataclass(frozen=True, slots=True)
class SourceArchiveContent:
    path: str
    content: bytes = field(repr=False)
    executable: bool = False


@dataclass(frozen=True, slots=True)
class SourceArchiveInspection:
    sha256: str
    expanded_size_bytes: int
    files: tuple[SourceArchiveFile, ...]
