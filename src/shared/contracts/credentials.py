"""Credential values and encryption ports used across Hub and Worker runtimes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

__all__ = ["DatabaseCredentials", "ResourceCredentialCipher"]


@dataclass(frozen=True, slots=True)
class DatabaseCredentials:
    user: str
    database: str
    password: str = field(repr=False)
    administrator_password: str = field(repr=False)


class ResourceCredentialCipher(Protocol):
    def encrypt(self, resource_id: UUID, credentials: DatabaseCredentials) -> bytes: ...

    def decrypt(self, resource_id: UUID, ciphertext: bytes, key_id: str) -> DatabaseCredentials: ...
