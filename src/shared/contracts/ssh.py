"""SSH credential and key-generation ports shared by Hub and Worker."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from uuid import UUID

from hub.domain.infrastructure.server import SshPrivateKey

__all__ = [
    "ServerCredentialCipher",
    "ServerCredentialCipherError",
    "SshDeploymentKeyGenerator",
    "SshDeploymentKeyPair",
]


class ServerCredentialCipherError(Exception):
    """Credential could not be encrypted or resolved using the configured key."""


class ServerCredentialCipher(ABC):
    @property
    @abstractmethod
    def key_id(self) -> str: ...

    @abstractmethod
    def encrypt(
        self, *, server_id: UUID, organization_id: UUID, private_key: SshPrivateKey
    ) -> bytes: ...

    @abstractmethod
    def decrypt(
        self,
        *,
        server_id: UUID,
        organization_id: UUID,
        ciphertext: bytes,
        key_id: str,
    ) -> SshPrivateKey: ...


@dataclass(frozen=True, slots=True)
class SshDeploymentKeyPair:
    private_key: SshPrivateKey
    public_key: str


class SshDeploymentKeyGenerator(ABC):
    @abstractmethod
    def generate(self) -> SshDeploymentKeyPair: ...
