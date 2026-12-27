from typing import ClassVar
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.provisioning import (
    ResourceCredentialCipher,
)
from hub.application.interfaces.resources import (
    ResourceRepository,
)
from hub.application.resources.reader import ResourceReader
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import ResourceNotReady
from hub.domain.resources.specification import DatabaseSpecification
from shared.mediator import AuthorizationMetadata, Query, query_handler


class DatabaseConnection(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    connection_string: str = Field(repr=False)
    host: str
    port: int
    database: str
    user: str
    instructions: str


class GetDatabaseConnectionQuery(BaseModel, Query[DatabaseConnection]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.database.connection.get", resource="resource"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    resource_id: UUID


@query_handler(GetDatabaseConnectionQuery)
class GetDatabaseConnectionHandler:
    def __init__(
        self,
        repository: ResourceRepository,
        reader: ResourceReader,
        cipher: ResourceCredentialCipher | None,
    ) -> None:
        self.repository, self.reader, self.cipher = repository, reader, cipher

    async def execute(self, query: GetDatabaseConnectionQuery) -> DatabaseConnection:
        if self.cipher is None:
            raise HubApplicationError(
                "credentials_unavailable", "Resource access is unavailable", kind="unavailable"
            )
        resource = await self.repository.get_for_update(
            resource_id=query.resource_id, project_id=query.project_id, shared_lock=True
        )
        if not isinstance(resource.specification, DatabaseSpecification):
            raise HubApplicationError(
                "resource_type_unsupported",
                "Database connection details are available only for database resources",
                kind="conflict",
            )
        now = await self.repository.current_time()
        try:
            resource.require_connection(now)
        except ResourceNotReady as error:
            raise HubApplicationError(
                "resource_not_ready", "Resource access is not available", kind="conflict"
            ) from error
        secret = await self.reader.connection(
            project_id=query.project_id, resource_id=query.resource_id
        )
        if secret is None:
            raise HubApplicationError(
                "resource_not_ready", "Resource access is not available", kind="conflict"
            )
        credentials = self.cipher.decrypt(secret.resource_id, secret.ciphertext, secret.key_id)
        endpoint = resource.endpoint
        assert endpoint is not None
        hostpart = f"[{endpoint.host}]" if ":" in endpoint.host else endpoint.host
        return DatabaseConnection(
            connection_string=(
                f"postgresql://{quote(credentials.user, safe='')}:"
                f"{quote(credentials.password, safe='')}@{hostpart}:{endpoint.port}/"
                f"{quote(credentials.database, safe='')}"
            ),
            host=endpoint.host,
            port=endpoint.port,
            database=credentials.database,
            user=credentials.user,
            instructions=(
                "Connect from the configured developer host or approved tunnel. "
                "This temporary database and its stored data are removed "
                "on deletion or lease expiry."
            ),
        )
