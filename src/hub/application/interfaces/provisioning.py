"""Durable resource execution and infrastructure provider contracts."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from uuid import UUID


@dataclass(frozen=True, slots=True)
class DatabaseCredentials:
    user: str
    database: str
    password: str = field(repr=False)
    administrator_password: str = field(repr=False)


class ResourceCredentialCipher(ABC):
    @abstractmethod
    def encrypt(self, resource_id: UUID, credentials: DatabaseCredentials) -> bytes: ...

    @abstractmethod
    def decrypt(self, resource_id: UUID, ciphertext: bytes, key_id: str) -> DatabaseCredentials: ...


class ProviderFailure(Exception):
    def __init__(self, code: str = "provider_unavailable", uncertain: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain
