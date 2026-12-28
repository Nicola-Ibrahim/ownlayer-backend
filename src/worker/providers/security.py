"""Generate worker-owned database credentials."""

from secrets import token_urlsafe
from uuid import uuid4

from hub.application.interfaces.provisioning import DatabaseCredentials
from worker.application.interfaces.provisioning import DatabaseCredentialGenerator


class SecureDatabaseCredentialGenerator(DatabaseCredentialGenerator):
    def generate(self) -> DatabaseCredentials:
        return DatabaseCredentials(
            user=f"u_{uuid4().hex[:20]}",
            database=f"db_{uuid4().hex[:20]}",
            password=token_urlsafe(32),
            administrator_password=token_urlsafe(32),
        )
