"""Organization- and server-bound encrypted SSH credentials."""

import json
from dataclasses import asdict
from secrets import token_urlsafe
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken

from worker.errors import WorkerFailure
from worker.jobs.resources.contracts import (
    DatabaseCredentialGenerator,
    DatabaseCredentials,
    ResourceCredentialCipher,
)


class SecureDatabaseCredentialGenerator(DatabaseCredentialGenerator):
    def generate(self) -> DatabaseCredentials:
        return DatabaseCredentials(
            user=f"u_{uuid4().hex[:20]}",
            database=f"db_{uuid4().hex[:20]}",
            password=token_urlsafe(32),
            administrator_password=token_urlsafe(32),
        )


class FernetResourceCredentialCipher(ResourceCredentialCipher):
    """Encrypt database credentials and bind ciphertext to one resource."""

    def __init__(self, key: str, key_id: str) -> None:
        self._fernet = Fernet(key.encode())
        self._key_id = key_id

    def encrypt(self, resource_id: UUID, credentials: DatabaseCredentials) -> bytes:
        return self._fernet.encrypt(
            json.dumps(
                {"resource_id": str(resource_id), "credentials": asdict(credentials)}
            ).encode()
        )

    def decrypt(self, resource_id: UUID, ciphertext: bytes, key_id: str) -> DatabaseCredentials:
        if key_id != self._key_id:
            raise WorkerFailure(
                "credential_key_unavailable", "Credential key is unavailable", kind="unavailable"
            )
        try:
            payload = json.loads(self._fernet.decrypt(ciphertext))
            if payload.get("resource_id") != str(resource_id):
                raise ValueError("credential resource binding is invalid")
            return DatabaseCredentials(**payload["credentials"])
        except (InvalidToken, ValueError, KeyError, TypeError) as error:
            raise WorkerFailure(
                "credential_invalid", "Stored credentials could not be decrypted", kind="invalid"
            ) from error
