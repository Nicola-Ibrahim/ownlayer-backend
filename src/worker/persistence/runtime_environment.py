"""Resolve deployment variables and fetch database access through Backend context."""

from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.delivery.application_deployment import ApplicationDeployment
from hub.domain.environments.instance import EnvironmentInstance, EnvironmentInstanceStatus
from hub.infra.persistence.environments.mapping import environment_instance_from_rows
from hub.infra.persistence.environments.models import (
    EnvironmentInstanceDeploymentRow,
    EnvironmentInstanceResourceRow,
    EnvironmentInstanceRow,
)
from ownlayer_contracts.resources import DatabaseRuntimeContextRequest
from worker.jobs.deployments.contracts import (
    DeploymentDatabaseContextReader,
    DeploymentDatabaseNetwork,
    DeploymentProviderFailure,
    DeploymentRuntimeEnvironment,
    DeploymentRuntimeEnvironmentReader,
)


class SQLAlchemyDeploymentRuntimeEnvironmentReader(DeploymentRuntimeEnvironmentReader):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        database_context: DeploymentDatabaseContextReader | None,
    ) -> None:
        self._sessions = sessions
        self._database_context = database_context

    async def resolve(
        self,
        *,
        deployment: ApplicationDeployment,
        environment: EnvironmentInstance | None,
    ) -> DeploymentRuntimeEnvironment:
        if (
            environment is None
            or environment.project_id != deployment.project_id
            or environment.id != deployment.environment_id
            or deployment.id not in environment.deployment_ids
            or deployment.target_id is None
            or environment.status is not EnvironmentInstanceStatus.PREPARING
            or environment.ready_resource_ids != frozenset(environment.resource_ids)
        ):
            raise DeploymentProviderFailure("deployment_environment_unavailable", retryable=False)

        secret_variables = tuple(
            variable
            for variable in deployment.specification.environment
            if variable.secret_reference is not None
        )
        expected_dependencies = (
            {("postgres", environment.database_version)}
            if environment.database_version is not None
            else set()
        )
        if (
            {(item.kind, item.version) for item in deployment.specification.dependencies}
            != expected_dependencies
            or (environment.database_version is not None and len(environment.resource_ids) != 1)
            or any(
                variable.name != "DATABASE_URL"
                or variable.secret_reference is None
                or variable.secret_reference.id not in environment.resource_ids
                for variable in secret_variables
            )
            or (bool(secret_variables) != (environment.database_version is not None))
        ):
            raise DeploymentProviderFailure("deployment_dependency_unavailable", retryable=False)

        variables: dict[str, str] = {}
        database_networks: list[DeploymentDatabaseNetwork] = []
        requests: list[DatabaseRuntimeContextRequest] = []
        try:
            async with self._sessions() as session:
                environment_row = await session.scalar(
                    select(EnvironmentInstanceRow).where(
                        EnvironmentInstanceRow.project_id == deployment.project_id,
                        EnvironmentInstanceRow.id == deployment.environment_id,
                    )
                )
                if environment_row is None:
                    raise DeploymentProviderFailure(
                        "deployment_environment_unavailable", retryable=False
                    )
                resource_links = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceResourceRow).where(
                            EnvironmentInstanceResourceRow.project_id == deployment.project_id,
                            EnvironmentInstanceResourceRow.environment_id
                            == deployment.environment_id,
                        )
                    )
                )
                deployment_links = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceDeploymentRow).where(
                            EnvironmentInstanceDeploymentRow.project_id == deployment.project_id,
                            EnvironmentInstanceDeploymentRow.environment_id
                            == deployment.environment_id,
                        )
                    )
                )
                current_environment = environment_instance_from_rows(
                    environment_row, resource_links, deployment_links
                )
                if (
                    current_environment != environment
                    or current_environment.status is not EnvironmentInstanceStatus.PREPARING
                    or deployment.id not in current_environment.deployment_ids
                ):
                    raise DeploymentProviderFailure(
                        "deployment_environment_changed", retryable=False
                    )

                for variable in deployment.specification.environment:
                    if variable.public_value is not None:
                        variables[variable.name] = variable.public_value
                        continue
                    reference = variable.secret_reference
                    if reference is None or reference.id not in current_environment.resource_ids:
                        raise DeploymentProviderFailure(
                            "deployment_dependency_unavailable", retryable=False
                        )
                    association = next(
                        (item for item in resource_links if item.resource_id == reference.id), None
                    )
                    if association is None or not association.ready:
                        raise DeploymentProviderFailure(
                            "deployment_dependency_unavailable", retryable=False
                        )
                    expected_version = current_environment.database_version
                    if expected_version is None:
                        raise DeploymentProviderFailure(
                            "deployment_dependency_unavailable", retryable=False
                        )
                    requests.append(
                        DatabaseRuntimeContextRequest(
                            project_id=deployment.project_id,
                            environment_id=current_environment.id,
                            deployment_id=deployment.id,
                            resource_id=reference.id,
                            target_id=deployment.target_id,
                            database_version=expected_version,
                        )
                    )
        except DeploymentProviderFailure:
            raise
        except SQLAlchemyError as error:
            raise DeploymentProviderFailure(
                "deployment_dependency_unavailable", retryable=True
            ) from error

        try:
            for request in requests:
                if self._database_context is None:
                    raise DeploymentProviderFailure(
                        "deployment_dependency_unavailable", retryable=False
                    )
                context = await self._database_context.get(request)
                if (
                    context.resource_id != request.resource_id
                    or context.target_id != request.target_id
                ):
                    raise DeploymentProviderFailure(
                        "deployment_dependency_unavailable", retryable=False
                    )
                network = DeploymentDatabaseNetwork(
                    resource_id=context.resource_id,
                    installation_id=context.installation_id,
                    generation=context.generation,
                    target_id=context.target_id,
                    provider_id=context.provider_id,
                )
                database_networks.append(network)
                variables["DATABASE_URL"] = (
                    f"postgresql://{quote(context.database_user, safe='')}:"
                    f"{quote(context.database_password.get_secret_value(), safe='')}@"
                    f"{network.network_alias}:5432/{quote(context.database_name, safe='')}"
                )
        except DeploymentProviderFailure:
            raise
        except Exception as error:
            raise DeploymentProviderFailure(
                "deployment_dependency_unavailable", retryable=True
            ) from error
        return DeploymentRuntimeEnvironment(tuple(variables.items()), tuple(database_networks))
