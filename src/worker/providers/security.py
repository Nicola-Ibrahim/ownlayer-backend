"""Organization- and server-bound encrypted SSH credentials."""

import json
from secrets import token_urlsafe
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from hub.application.interfaces.infrastructure import (
    ServerCredentialCipher,
    ServerCredentialCipherError,
    SshDeploymentKeyGenerator,
    SshDeploymentKeyPair,
    SshPrivateKey,
)
from hub.application.interfaces.provisioning import DatabaseCredentials
from worker.jobs.resources.contracts import DatabaseCredentialGenerator


class SecureDatabaseCredentialGenerator(DatabaseCredentialGenerator):
    def generate(self) -> DatabaseCredentials:
        return DatabaseCredentials(
            user=f"u_{uuid4().hex[:20]}",
            database=f"db_{uuid4().hex[:20]}",
            password=token_urlsafe(32),
            administrator_password=token_urlsafe(32),
        )


class FernetServerCredentialCipher(ServerCredentialCipher):
    def __init__(self, key: str, key_id: str) -> None:
        self._fernet = Fernet(key.encode())
        self._key_id = key_id

    @property
    def key_id(self) -> str:
        return self._key_id

    def encrypt(
        self, *, server_id: UUID, organization_id: UUID, private_key: SshPrivateKey
    ) -> bytes:
        if not isinstance(private_key, SshPrivateKey):
            raise ServerCredentialCipherError("SSH credential is invalid.")
        payload = json.dumps(
            {
                "server_id": str(server_id),
                "organization_id": str(organization_id),
                "private_key": private_key.value,
            }
        )
        return self._fernet.encrypt(payload.encode())

    def decrypt(
        self,
        *,
        server_id: UUID,
        organization_id: UUID,
        ciphertext: bytes,
        key_id: str,
    ) -> SshPrivateKey:
        if key_id != self.key_id:
            raise ServerCredentialCipherError("SSH credential key is unavailable.")
        try:
            payload = json.loads(self._fernet.decrypt(ciphertext))
        except (InvalidToken, ValueError, TypeError) as error:
            raise ServerCredentialCipherError("SSH credential cannot be decrypted.") from error
        if (
            not isinstance(payload, dict)
            or payload.get("server_id") != str(server_id)
            or payload.get("organization_id") != str(organization_id)
            or not isinstance(payload.get("private_key"), str)
        ):
            raise ServerCredentialCipherError("SSH credential binding is invalid.")
        try:
            return SshPrivateKey(payload["private_key"])
        except ValueError as error:
            raise ServerCredentialCipherError("SSH credential is invalid.") from error


class Ed25519DeploymentKeyGenerator(SshDeploymentKeyGenerator):
    """Generate a dedicated OpenSSH deployment key, separate from management access."""

    def generate(self) -> SshDeploymentKeyPair:
        private_key = Ed25519PrivateKey.generate()
        private_text = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.OpenSSH,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("ascii")
        public_text = (
            private_key.public_key()
            .public_bytes(
                encoding=serialization.Encoding.OpenSSH,
                format=serialization.PublicFormat.OpenSSH,
            )
            .decode("ascii")
        )
        return SshDeploymentKeyPair(
            private_key=SshPrivateKey(private_text),
            public_key=public_text,
        )
