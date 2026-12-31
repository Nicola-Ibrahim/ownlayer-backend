"""Project-scoped resolution of deployment secrets from ready resources."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from hub.domain.delivery.specification import (
    DatabaseDependency,
    RuntimeVariable,
    SecretReference,
)
from hub.domain.environments.instance import (
    EnvironmentInstance,
    EnvironmentInstanceStatus,
)
from hub.infra.persistence.environments.mapping import (
    environment_instance_associations,
    environment_instance_row_from_state,
)
from ownlayer_contracts.resources import DatabaseRuntimeContext, DatabaseRuntimeContextRequest
from worker.jobs.deployments.context import BackendDeploymentDatabaseContextReader
from worker.jobs.deployments.contracts import (
    DeploymentDatabaseNetwork,
    DeploymentProviderFailure,
)
from worker.persistence.runtime_environment import (
    SQLAlchemyDeploymentRuntimeEnvironmentReader,
)

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


class ContextReader:
    def __init__(self) -> None:
        self.requests = []
        self.target_id = "deployment-target"

    async def get(self, request):
        self.requests.append(request)
        return DatabaseRuntimeContext(
            resource_id=RESOURCE_ID,
            installation_id=INSTALLATION_ID,
            generation=1,
            target_id=self.target_id,
            provider_id=f"dh-{INSTALLATION_ID.hex[:8]}-{RESOURCE_ID.hex}",
            database_user="runtime-user",
            database_name="runtime-db",
            database_password=SecretStr("secret value"),
        )


class Session:
    def __init__(self, *, environment_row, resource_link, deployment_link):
        self.environment_row = environment_row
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
            1: self.environment_row,
        }[self.scalar_calls]

    async def scalars(self, _statement):
        self.scalars_calls += 1
        return (self.resource_link,) if self.scalars_calls == 1 else (self.deployment_link,)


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


def _reader_and_session(deployment):
    environment = _environment(deployment)
    resource_links, deployment_links = environment_instance_associations(environment)
    session = Session(
        environment_row=environment_instance_row_from_state(environment),
        resource_link=resource_links[0],
        deployment_link=deployment_links[0],
    )
    context = ContextReader()
    reader = SQLAlchemyDeploymentRuntimeEnvironmentReader(lambda: session, context)
    return reader, session, environment, context


def _secret_deployment():
    from tests.unit.test_application_deployment_worker import requested_deployment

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
    reader, session, environment, context = _reader_and_session(deployment)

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
    assert session.scalar_calls == 1
    assert context.requests[0].deployment_id == deployment.id


def test_backend_database_context_reader_deserializes_authenticated_http_response(monkeypatch):
    context = DatabaseRuntimeContext(
        resource_id=RESOURCE_ID,
        installation_id=INSTALLATION_ID,
        generation=1,
        target_id="deployment-target",
        provider_id=f"dh-{INSTALLATION_ID.hex[:8]}-{RESOURCE_ID.hex}",
        database_user="runtime-user",
        database_name="runtime-db",
        database_password=SecretStr("runtime-password"),
    )

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, *, json, headers):
            assert url == "https://backend.example.test/internal/deployments/database-context"
            assert json["resource_id"] == str(RESOURCE_ID)
            assert headers["Authorization"] == "Bearer " + "t" * 32
            return httpx.Response(
                200,
                json=context.model_dump(mode="json"),
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr("worker.jobs.deployments.context.httpx.AsyncClient", lambda **_: Client())
    reader = BackendDeploymentDatabaseContextReader(
        "https://backend.example.test", SecretStr("t" * 32)
    )
    request = DatabaseRuntimeContextRequest(
        project_id=uuid4(),
        environment_id=uuid4(),
        deployment_id=uuid4(),
        resource_id=RESOURCE_ID,
        target_id="deployment-target",
        database_version="16",
    )

    result = asyncio.run(reader.get(request))

    assert result.database_password.get_secret_value() == "runtime-password"


def test_runtime_environment_rejects_resource_outside_environment_before_database_access():
    deployment = _secret_deployment()
    reader, session, environment, _context = _reader_and_session(deployment)
    mismatched_environment = replace(environment, project_id=uuid4())

    with pytest.raises(DeploymentProviderFailure) as error:
        asyncio.run(reader.resolve(deployment=deployment, environment=mismatched_environment))

    assert error.value.code == "deployment_environment_unavailable"
    assert session.scalar_calls == 0


def test_runtime_environment_rejects_database_version_mismatch():
    deployment = _secret_deployment()
    reader, session, environment, context = _reader_and_session(deployment)
    context.target_id = "wrong-target"

    with pytest.raises(DeploymentProviderFailure) as error:
        asyncio.run(reader.resolve(deployment=deployment, environment=environment))

    assert error.value.code == "deployment_dependency_unavailable"
