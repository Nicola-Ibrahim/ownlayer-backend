"""Resolve deployment runtime variables only through authenticated Backend context."""

from urllib.parse import quote
from uuid import UUID

from ownlayer_contracts.delivery import DeploymentRuntimeContextRequest
from ownlayer_contracts.resources import DatabaseRuntimeContextRequest
from worker.jobs.deployments.contracts import (
    DeploymentDatabaseContextReader,
    DeploymentDatabaseNetwork,
    DeploymentProviderFailure,
    DeploymentRuntimeContextReader,
    DeploymentRuntimeEnvironment,
    DeploymentRuntimeEnvironmentReader,
)


class BackendDeploymentRuntimeEnvironmentReader(DeploymentRuntimeEnvironmentReader):
    def __init__(
        self,
        context: DeploymentRuntimeContextReader | None,
        database_context: DeploymentDatabaseContextReader | None,
    ) -> None:
        self._context = context
        self._database_context = database_context

    async def resolve(
        self, *, deployment_id: UUID, generation: int
    ) -> DeploymentRuntimeEnvironment:
        if self._context is None:
            raise DeploymentProviderFailure(
                "deployment_runtime_context_unavailable", retryable=False
            )
        request = DeploymentRuntimeContextRequest(
            deployment_id=deployment_id,
            generation=generation,
        )
        try:
            context = await self._context.get(request)
        except Exception as error:
            raise DeploymentProviderFailure(
                "deployment_runtime_context_unavailable", retryable=True
            ) from error
        if (context.deployment_id, context.generation) != (deployment_id, generation):
            raise DeploymentProviderFailure("deployment_runtime_context_invalid", retryable=False)

        variables: dict[str, str] = {}
        database_networks: list[DeploymentDatabaseNetwork] = []
        for variable in context.variables if context.status != "deleting" else ():
            if variable.public_value is not None:
                variables[variable.name] = variable.public_value
                continue
            if (
                variable.resource_id is None
                or context.database_version is None
                or variable.name != "DATABASE_URL"
                or self._database_context is None
            ):
                raise DeploymentProviderFailure(
                    "deployment_dependency_unavailable", retryable=False
                )
            database_request = DatabaseRuntimeContextRequest(
                project_id=context.project_id,
                environment_id=context.environment_id,
                deployment_id=context.deployment_id,
                resource_id=variable.resource_id,
                target_id=context.target_id,
                database_version=context.database_version,
            )
            try:
                database = await self._database_context.get(database_request)
            except Exception as error:
                raise DeploymentProviderFailure(
                    "deployment_dependency_unavailable", retryable=True
                ) from error
            if (
                database.resource_id != variable.resource_id
                or database.target_id != context.target_id
                or database.provider_id
                != f"dh-{database.installation_id.hex[:8]}-{database.resource_id.hex}"
            ):
                raise DeploymentProviderFailure(
                    "deployment_dependency_unavailable", retryable=False
                )
            network = DeploymentDatabaseNetwork(
                resource_id=database.resource_id,
                installation_id=database.installation_id,
                generation=database.generation,
                target_id=database.target_id,
                provider_id=database.provider_id,
            )
            database_networks.append(network)
            variables[variable.name] = (
                f"postgresql://{quote(database.database_user, safe='')}:"
                f"{quote(database.database_password.get_secret_value(), safe='')}@"
                f"{network.network_alias}:5432/{quote(database.database_name, safe='')}"
            )
        return DeploymentRuntimeEnvironment(
            tuple(variables.items()), tuple(database_networks), execution_context=context
        )
