"""Project-scoped resolution of deployment secrets from ready resources."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hub.application.interfaces.provisioning import DatabaseCredentials
from hub.domain.delivery.specification import (
    DatabaseDependency,
    RuntimeVariable,
    SecretReference,
)
from hub.domain.environments.instance import (
    EnvironmentInstance,
    EnvironmentInstanceStatus,
)
from shared.infra.persistence.hub.environments.mapping import (
    environment_instance_associations,
    environment_instance_row_from_state,
)
from shared.infra.persistence.hub.resources.models import ResourceRow, ResourceSecretRow
from worker.jobs.deployments.contracts import (
    DeploymentDatabaseNetwork,
    DeploymentProviderFailure,
)
from worker.persistence.runtime_environment import (
    SQLAlchemyDeploymentRuntimeEnvironmentReader,
)

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


class CredentialCipher:
    def decrypt(self, resource_id, ciphertext, key_id):
        assert resource_id == RESOURCE_ID
        assert ciphertext == b"encrypted"
        assert key_id == "key-1"
        return DatabaseCredentials(
            user="runtime-user",
            database="runtime-db",
            password="secret value",
            administrator_password="admin secret",
        )


class Session:
    def __init__(self, *, environment_row, resource_row, resource_link, deployment_link):
        self.environment_row = environment_row
        self.resource_row = resource_row
        self.resource_link = resource_link
        self.deployment_link = deployment_link
        self.scalar_calls = 0
        self.scalars_calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    @asynccontextmanager
    async def begin(self):
        yield

    async def scalar(self, _statement):
        self.scalar_calls += 1
        return {
            1: NOW,
            2: self.environment_row,
            3: self.resource_row,
        }[self.scalar_calls]

    async def scalars(self, _statement):
        self.scalars_calls += 1
        return (self.resource_link,) if self.scalars_calls == 1 else (self.deployment_link,)

    async def get(self, model, _resource_id):
        assert model is ResourceSecretRow
        return ResourceSecretRow(resource_id=RESOURCE_ID, key_id="key-1", ciphertext=b"encrypted")


DEFINITION_ID, OWNER_ID, RESOURCE_ID, INSTALLATION_ID = (uuid4() for _ in range(4))


def _environment(deployment):
    return EnvironmentInstance(
        id=deployment.environment_id,
        project_id=deployment.project_id,
        definition_id=DEFINITION_ID,
        owner_id=OWNER_ID,
        source_repository_id=None,
        source_revision=None,
        build_id=None,
        build_ready=False,
        pull_request_number=None,
        database_version="16",
        resource_ids=(RESOURCE_ID,),
        deployment_ids=(deployment.id,),
        ready_resource_ids=frozenset({RESOURCE_ID}),
        ready_deployment_ids=frozenset(),
        pending_resource_cleanup_ids=frozenset(),
        pending_deployment_cleanup_ids=frozenset(),
        status=EnvironmentInstanceStatus.PREPARING,
        generation=1,
        version=3,
        created_at=NOW - timedelta(minutes=5),
        expires_at=NOW + timedelta(hours=3),
    )


def _resource_row(environment):
    return ResourceRow(
        id=RESOURCE_ID,
        project_id=environment.project_id,
        environment_id=environment.definition_id,
        owner_id=environment.owner_id,
        display_name="preview-db",
        template_id="postgres",
        target_id="deployment-target",
        size_id="small",
        configuration={
            "version": "16",
            "max_lifetime_seconds": 86400,
            "cpu_millis": 100,
            "memory_bytes": 1024,
            "storage_bytes": 1024,
            "storage_enforcement": "reservation_only",
        },
        desired_state="running",
        status="ready",
        revision=1,
        generation=1,
        installation_id=INSTALLATION_ID,
        endpoint={"host": "2001:db8::4", "port": 5432},
        created_at=NOW - timedelta(minutes=3),
        expires_at=NOW + timedelta(hours=2),
        failure_code=None,
        deletion_reason=None,
        deleted_at=None,
        work_reference=None,
        provider_id=f"dh-{INSTALLATION_ID.hex[:8]}-{RESOURCE_ID.hex}",
    )


def _reader_and_session(deployment):
    environment = _environment(deployment)
    resource_links, deployment_links = environment_instance_associations(environment)
    session = Session(
        environment_row=environment_instance_row_from_state(environment),
        resource_row=_resource_row(environment),
        resource_link=resource_links[0],
        deployment_link=deployment_links[0],
    )
    reader = SQLAlchemyDeploymentRuntimeEnvironmentReader(lambda: session, CredentialCipher())
    return reader, session, environment


def _secret_deployment():
    from tests.unit.test_deployment_worker import requested_deployment

    deployment = requested_deployment()
    variables = (
        RuntimeVariable(name="DATABASE_URL", secret_reference=SecretReference(RESOURCE_ID)),
        RuntimeVariable(name="LOG_LEVEL", public_value="info"),
    )
    return replace(
        deployment,
        specification=replace(
            deployment.specification,
            dependencies=(DatabaseDependency("postgres", "16"),),
            environment=variables,
        ),
    )


def test_runtime_environment_resolves_associated_secret_and_hides_values():
    deployment = _secret_deployment()
    reader, session, environment = _reader_and_session(deployment)

    resolved = asyncio.run(reader.resolve(deployment=deployment, environment=environment))

    values = dict(resolved.variables)
    assert values["DATABASE_URL"] == (
        f"postgresql://runtime-user:secret%20value@postgres-{RESOURCE_ID.hex}:5432/runtime-db"
    )
    assert values["LOG_LEVEL"] == "info"
    assert resolved.database_networks == (
        DeploymentDatabaseNetwork(
            resource_id=RESOURCE_ID,
            installation_id=INSTALLATION_ID,
            generation=1,
            target_id="deployment-target",
            provider_id=f"dh-{INSTALLATION_ID.hex[:8]}-{RESOURCE_ID.hex}",
        ),
    )
    assert "secret value" not in repr(resolved)
    assert session.scalar_calls == 3


def test_runtime_environment_rejects_resource_outside_environment_before_database_access():
    deployment = _secret_deployment()
    reader, session, environment = _reader_and_session(deployment)
    mismatched_environment = replace(environment, project_id=uuid4())

    with pytest.raises(DeploymentProviderFailure) as error:
        asyncio.run(reader.resolve(deployment=deployment, environment=mismatched_environment))

    assert error.value.code == "deployment_environment_unavailable"
    assert session.scalar_calls == 0


def test_runtime_environment_rejects_database_version_mismatch():
    deployment = _secret_deployment()
    reader, session, environment = _reader_and_session(deployment)
    session.resource_row.configuration["version"] = "15"

    with pytest.raises(DeploymentProviderFailure) as error:
        asyncio.run(reader.resolve(deployment=deployment, environment=environment))

    assert error.value.code == "deployment_dependency_unavailable"
