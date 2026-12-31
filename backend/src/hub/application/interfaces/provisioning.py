"""Hub resource credential and infrastructure provider contracts."""

from typing import Protocol
from uuid import UUID

from shared.database_credentials import DatabaseCredentials

__all__ = ["DatabaseCredentials", "ResourceCredentialCipher", "ProviderFailure"]


class ResourceCredentialCipher(Protocol):
    @property
    def key_id(self) -> str: ...

    def encrypt(self, resource_id: UUID, credentials: DatabaseCredentials) -> bytes: ...

    def decrypt(self, resource_id: UUID, ciphertext: bytes, key_id: str) -> DatabaseCredentials: ...


class DatabaseCredentialGenerator(Protocol):
    def generate(self) -> DatabaseCredentials: ...


class ProviderFailure(Exception):
    def __init__(self, code: str = "provider_unavailable", uncertain: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain
