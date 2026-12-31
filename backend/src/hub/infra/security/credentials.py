"""Authenticated resource credential encryption shared by API and Worker."""

import json
from dataclasses import asdict
from secrets import token_urlsafe
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken

from hub.application.interfaces.provisioning import (
    DatabaseCredentials,
    ProviderFailure,
    ResourceCredentialCipher,
)


class FernetResourceCredentialCipher(ResourceCredentialCipher):
    def __init__(self, key: str, key_id: str) -> None:
        self._cipher = Fernet(key.encode())
        self._key_id = key_id

    @property
    def key_id(self) -> str:
        return self._key_id

    def encrypt(self, resource_id: UUID, credentials: DatabaseCredentials) -> bytes:
        return self._cipher.encrypt(
            json.dumps(
                {"resource_id": str(resource_id), "credentials": asdict(credentials)}
            ).encode()
        )

    def decrypt(self, resource_id: UUID, ciphertext: bytes, key_id: str) -> DatabaseCredentials:
        if key_id != self.key_id:
            raise ProviderFailure("credential_key_unavailable", False)
        try:
            data = json.loads(self._cipher.decrypt(ciphertext))
            if data["resource_id"] != str(resource_id):
                raise ProviderFailure("credential_invalid", False)
            return DatabaseCredentials(**data["credentials"])
        except (InvalidToken, ValueError, KeyError, TypeError) as error:
            raise ProviderFailure("credential_invalid", False) from error


class SecureDatabaseCredentialGenerator:
    def generate(self) -> DatabaseCredentials:
        return DatabaseCredentials(
            user=f"u_{uuid4().hex[:20]}",
            database=f"db_{uuid4().hex[:20]}",
            password=token_urlsafe(32),
            administrator_password=token_urlsafe(32),
        )
