"""Authorize database credentials for a Worker deployment execution."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, SecretStr

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.provisioning import ResourceCredentialCipher
from hub.application.interfaces.resources import ResourceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.environments.instance import EnvironmentInstanceStatus
from hub.domain.errors import ResourceNotReady
from hub.domain.resources.specification import DatabaseSpecification
from ownlayer_contracts.resources import DatabaseRuntimeContext, DatabaseRuntimeContextRequest


class GetDatabaseRuntimeContextCommand(BaseModel, Command[DatabaseRuntimeContext]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.deployment.context", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    request: DatabaseRuntimeContextRequest


@command_handler(GetDatabaseRuntimeContextCommand)
class GetDatabaseRuntimeContextHandler:
    def __init__(
        self,
        resources: ResourceRepository,
        environments: EnvironmentInstanceRepository,
        cipher: ResourceCredentialCipher | None,
    ) -> None:
        self._resources = resources
        self._environments = environments
        self._cipher = cipher

    async def execute(self, command: GetDatabaseRuntimeContextCommand) -> DatabaseRuntimeContext:
        request = command.request
        environment = await self._environments.get(
            project_id=request.project_id, instance_id=request.environment_id
        )
        if (
            environment is None
            or environment.status is not EnvironmentInstanceStatus.PREPARING
            or request.deployment_id not in environment.deployment_ids
            or request.resource_id not in environment.ready_resource_ids
            or environment.database_version != request.database_version
        ):
            raise self._unavailable()

        resource = await self._resources.get_for_update(
            resource_id=request.resource_id, project_id=request.project_id, shared_lock=True
        )
        if (
            resource.project_id != request.project_id
            or resource.environment_id != environment.definition_id
            or not isinstance(resource.specification, DatabaseSpecification)
            or resource.specification.target_id != request.target_id
            or resource.specification.version != request.database_version
        ):
            raise self._unavailable()
        try:
            resource.require_connection(await self._resources.current_time())
        except ResourceNotReady as error:
            raise self._unavailable() from error
        secret = await self._resources.connection(
            project_id=request.project_id, resource_id=request.resource_id
        )
        if secret is None or self._cipher is None or resource.provider_id is None:
            raise self._unavailable()
        credentials = self._cipher.decrypt(secret.resource_id, secret.ciphertext, secret.key_id)
        return DatabaseRuntimeContext(
            resource_id=resource.id,
            installation_id=resource.installation_id,
            generation=resource.generation,
            target_id=resource.specification.target_id,
            provider_id=resource.provider_id,
            database_user=credentials.user,
            database_name=credentials.database,
            database_password=SecretStr(credentials.password),
        )

    @staticmethod
    def _unavailable() -> HubApplicationError:
        return HubApplicationError(
            "deployment_dependency_unavailable",
            "Deployment database access is not available",
            kind="conflict",
        )
