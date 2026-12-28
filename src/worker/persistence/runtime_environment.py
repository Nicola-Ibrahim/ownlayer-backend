"""Resolve deployment environment values from approved public inputs and resources."""

from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.interfaces.provisioning import ResourceCredentialCipher
from hub.domain.delivery.deployment import Deployment
from hub.domain.environments.instance import EnvironmentInstance, EnvironmentInstanceStatus
from hub.domain.errors import ResourceNotReady
from hub.infra.persistence.delivery.deployment_models import EnvironmentInstanceDeploymentRow
from hub.infra.persistence.environments.mapping import environment_instance_from_rows
from hub.infra.persistence.environments.models import (
    EnvironmentInstanceResourceRow,
    EnvironmentInstanceRow,
)
from hub.infra.persistence.resources.mapping import resource_from_row
from hub.infra.persistence.resources.models import ResourceRow, ResourceSecretRow
from worker.jobs.deployments.contracts import (
    DeploymentDatabaseNetwork,
    DeploymentProviderFailure,
    DeploymentRuntimeEnvironment,
    DeploymentRuntimeEnvironmentReader,
)


class SQLAlchemyDeploymentRuntimeEnvironmentReader(DeploymentRuntimeEnvironmentReader):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        cipher: ResourceCredentialCipher | None,
    ) -> None:
        self._sessions = sessions
        self._cipher = cipher

    async def resolve(
        self,
        *,
        deployment: Deployment,
        environment: EnvironmentInstance | None,
    ) -> DeploymentRuntimeEnvironment:
        if (
            environment is None
            or environment.project_id != deployment.project_id
            or environment.id != deployment.environment_id
            or deployment.id not in environment.deployment_ids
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
        try:
            async with self._sessions() as session, session.begin():
                now = await session.scalar(select(func.clock_timestamp()))
                if now is None:
                    raise DeploymentProviderFailure(
                        "deployment_dependency_unavailable", retryable=True
                    )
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
                    resource_row = await session.scalar(
                        select(ResourceRow).where(
                            ResourceRow.id == reference.id,
                            ResourceRow.project_id == deployment.project_id,
                            ResourceRow.environment_id == current_environment.definition_id,
                        )
                    )
                    secret_row = await session.get(ResourceSecretRow, reference.id)
                    if resource_row is None or secret_row is None or self._cipher is None:
                        raise DeploymentProviderFailure(
                            "deployment_dependency_unavailable", retryable=False
                        )
                    resource = resource_from_row(resource_row)
                    expected_version = environment.database_version
                    if (
                        expected_version is None
                        or resource.specification.template_id != "postgres"
                        or resource.specification.version != expected_version
                        or resource.specification.target_id != deployment.target_id
                        or resource.provider_id is None
                    ):
                        raise DeploymentProviderFailure(
                            "deployment_dependency_unavailable", retryable=False
                        )
                    try:
                        resource.require_connection(now)
                    except ResourceNotReady as error:
                        raise DeploymentProviderFailure(
                            "deployment_dependency_unavailable", retryable=False
                        ) from error
                    credentials = self._cipher.decrypt(
                        reference.id,
                        secret_row.ciphertext,
                        secret_row.key_id,
                    )
                    endpoint = resource.endpoint
                    if endpoint is None:
                        raise DeploymentProviderFailure(
                            "deployment_dependency_unavailable", retryable=False
                        )
                    network = DeploymentDatabaseNetwork(
                        resource_id=resource.id,
                        installation_id=resource.installation_id,
                        generation=resource.generation,
                        target_id=resource.specification.target_id,
                        provider_id=resource.provider_id,
                    )
                    database_networks.append(network)
                    variables[variable.name] = (
                        f"postgresql://{quote(credentials.user, safe='')}:"
                        f"{quote(credentials.password, safe='')}@{network.network_alias}:5432/"
                        f"{quote(credentials.database, safe='')}"
                    )
        except DeploymentProviderFailure:
            raise
        except SQLAlchemyError as error:
            raise DeploymentProviderFailure(
                "deployment_dependency_unavailable", retryable=True
            ) from error
        except Exception as error:
            raise DeploymentProviderFailure(
                "deployment_dependency_unavailable", retryable=False
            ) from error
        return DeploymentRuntimeEnvironment(tuple(variables.items()), tuple(database_networks))
