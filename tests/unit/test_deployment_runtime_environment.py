"""Resolve deployment runtime variables through authenticated Backend context."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from ownlayer_contracts.delivery import (
    DeploymentRuntimeContext,
    DeploymentRuntimeVariableContext,
)
from ownlayer_contracts.resources import DatabaseRuntimeContext, DatabaseRuntimeContextRequest
from worker.jobs.deployments.context import BackendDeploymentDatabaseContextReader
from worker.jobs.deployments.contracts import (
    DeploymentDatabaseNetwork,
    DeploymentProviderFailure,
)
from worker.persistence.runtime_environment import (
    BackendDeploymentRuntimeEnvironmentReader,
)

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


RESOURCE_ID, INSTALLATION_ID, DEPLOYMENT_ID, PROJECT_ID, ENVIRONMENT_ID = (
    uuid4() for _ in range(5)
)


class ContextReader:
    def __init__(self, context: DeploymentRuntimeContext) -> None:
        self.context = context
        self.requests = []

    async def get(self, request):
        self.requests.append(request)
        return self.context


class DatabaseContextReader:
    def __init__(self) -> None:
        self.requests = []

    async def get(self, request):
        self.requests.append(request)
        return DatabaseRuntimeContext(
            resource_id=RESOURCE_ID,
            installation_id=INSTALLATION_ID,
            generation=1,
            target_id="deployment-target",
            provider_id=f"dh-{INSTALLATION_ID.hex[:8]}-{RESOURCE_ID.hex}",
            database_user="runtime-user",
            database_name="runtime-db",
            database_password=SecretStr("secret value"),
        )


def _context() -> DeploymentRuntimeContext:
    return DeploymentRuntimeContext(
        deployment_id=DEPLOYMENT_ID,
        project_id=PROJECT_ID,
        environment_id=ENVIRONMENT_ID,
        repository_id=uuid4(),
        build_id=uuid4(),
        generation=1,
        version=3,
        attempt=1,
        status="deploying",
        target_id="deployment-target",
        image_registry="registry.example.test",
        image_repository="project/service",
        image_digest="sha256:" + "a" * 64,
        source_commit_sha="b" * 40,
        configuration_digest="c" * 64,
        service_name="service",
        port=8000,
        cpu_millis=500,
        memory_bytes=536870912,
        health_path="/health",
        health_timeout_seconds=5,
        database_version="16",
        variables=(
            DeploymentRuntimeVariableContext(name="LOG_LEVEL", public_value="info"),
            DeploymentRuntimeVariableContext(name="DATABASE_URL", resource_id=RESOURCE_ID),
        ),
    )


def test_runtime_environment_resolves_backend_approved_secret_and_hides_values():
    context = ContextReader(_context())
    database_context = DatabaseContextReader()
    reader = BackendDeploymentRuntimeEnvironmentReader(context, database_context)

    resolved = asyncio.run(reader.resolve(deployment_id=DEPLOYMENT_ID, generation=1))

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
    assert len(context.requests) == 1
    assert context.requests[0].deployment_id == DEPLOYMENT_ID
    assert database_context.requests[0].environment_id == ENVIRONMENT_ID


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


def test_runtime_environment_rejects_mismatched_backend_generation():
    context = ContextReader(_context())

    reader = BackendDeploymentRuntimeEnvironmentReader(context, DatabaseContextReader())

    with pytest.raises(DeploymentProviderFailure) as error:
        asyncio.run(reader.resolve(deployment_id=DEPLOYMENT_ID, generation=2))

    assert error.value.code == "deployment_runtime_context_invalid"
