"""Backend-authorized context reads and Worker deserialization contracts."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from hub.application.interfaces.provisioning import DatabaseCredentials
from hub.application.interfaces.resources import ResourceConnectionSecret, ResourceExecutionFacts
from hub.application.resources.complete_resource_operation import (
    CompleteResourceOperationCommand,
    CompleteResourceOperationHandler,
)
from hub.application.resources.get_database_runtime_context import (
    GetDatabaseRuntimeContextCommand,
    GetDatabaseRuntimeContextHandler,
)
from hub.application.resources.get_resource_execution_context import (
    GetResourceExecutionContextCommand,
    GetResourceExecutionContextHandler,
)
from hub.domain.environments.instance import EnvironmentInstanceStatus
from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.resource import Resource, ResourceEndpoint, ResourceName, ResourceStatus
from hub.domain.resources.specification import DatabaseSpecification
from ownlayer_contracts.resources import (
    DatabaseRuntimeContextRequest,
    ResourceExecutionContextRequest,
    ResourceExecutionResultMessage,
    ResourceProviderEndpointMessage,
)

NOW = datetime(2026, 12, 30, tzinfo=UTC)
RESOURCE_ID = UUID("11111111-1111-4111-8111-111111111111")
PROJECT_ID = UUID("22222222-2222-4222-8222-222222222222")
INSTALLATION_ID = UUID("33333333-3333-4333-8333-333333333333")
OPERATION_ID = UUID("44444444-4444-4444-8444-444444444444")


class ResourceRepository:
    def __init__(self) -> None:
        resource = Resource.request(
            resource_id=RESOURCE_ID,
            project_id=PROJECT_ID,
            environment_id=UUID("66666666-6666-4666-8666-666666666666"),
            owner_id=UUID("55555555-5555-4555-8555-555555555555"),
            installation_id=INSTALLATION_ID,
            name=ResourceName("test-db"),
            specification=DatabaseSpecification(
                "postgres", "16", "local", "small", 250, 1024, 2048
            ),
            now=NOW,
            ttl_seconds=3600,
            max_lifetime_seconds=7200,
        ).accepted_at(NOW)
        operation = ResourceOperation.provisioning_requested(
            operation_id=OPERATION_ID,
            resource_id=resource.id,
            generation=resource.generation,
            now=NOW,
        )
        self.facts = ResourceExecutionFacts(resource=resource, operation=operation)

    async def find_execution(self, _operation_id: UUID) -> ResourceExecutionFacts | None:
        return self.facts

    async def current_time(self) -> datetime:
        return NOW

    async def connection(self, *, project_id: UUID, resource_id: UUID):
        assert project_id == PROJECT_ID
        assert resource_id == RESOURCE_ID
        return ResourceConnectionSecret(resource_id, b"ciphertext", "key-1")


class CredentialCipher:
    key_id = "key-1"

    def decrypt(self, resource_id: UUID, ciphertext: bytes, key_id: str) -> DatabaseCredentials:
        assert (resource_id, ciphertext, key_id) == (RESOURCE_ID, b"ciphertext", "key-1")
        return DatabaseCredentials("app_user", "app_db", "app-password", "admin-password")

    def encrypt(self, resource_id: UUID, credentials: DatabaseCredentials) -> bytes:
        raise AssertionError("Context reads never encrypt credentials")


class ResultRepository(ResourceRepository):
    def __init__(self, *, deleting: bool = False) -> None:
        super().__init__()
        if deleting:
            resource, operation, _ = self.facts.resource.request_deletion_operation(
                None,
                operation_id=uuid4(),
                now=NOW,
            )
            self.facts = ResourceExecutionFacts(resource=resource, operation=operation)
        self.saved: list[ResourceExecutionFacts] = []
        self.released: list[UUID] = []
        self.removed_connections: list[UUID] = []

    async def get_execution_for_update(self, operation_id: UUID) -> ResourceExecutionFacts | None:
        return self.facts if self.facts.operation.id == operation_id else None

    async def save_execution_result(self, resource: Resource, operation: ResourceOperation) -> None:
        self.facts = ResourceExecutionFacts(resource=resource, operation=operation)
        self.saved.append(self.facts)

    async def load_deletion_operation(self, *, resource_id: UUID, resource_generation: int):
        return None

    async def save_deletion(self, resource: Resource, operation: ResourceOperation) -> None:
        self.facts = ResourceExecutionFacts(resource=resource, operation=self.facts.operation)

    async def release_capacity(self, resource_id: UUID, *, at: datetime) -> None:
        self.released.append(resource_id)

    async def remove_connection(self, resource_id: UUID) -> None:
        self.removed_connections.append(resource_id)


class ResultOutbox:
    def __init__(self) -> None:
        self.scheduled: list[tuple[UUID, datetime | None]] = []

    async def schedule(self, message, *, available_at=None) -> None:
        self.scheduled.append((UUID(message.payload["operation_id"]), available_at))


def result_message(
    operation_id: UUID,
    *,
    action: str = "provision",
    generation: int = 1,
    outcome: str = "succeeded",
) -> ResourceExecutionResultMessage:
    return ResourceExecutionResultMessage(
        operation_id=operation_id,
        resource_id=RESOURCE_ID,
        generation=generation,
        action=action,
        outcome=outcome,
        attempt=1,
        endpoint=(
            ResourceProviderEndpointMessage(host="db.example.com", port=5432, provider_id="pg-1")
            if outcome == "succeeded" and action != "delete"
            else None
        ),
        provider_absent=True if action == "delete" else None,
        error_code="provider_unavailable" if outcome != "succeeded" else None,
        occurred_at=NOW,
    )


def test_backend_execution_context_reads_authorized_credentials() -> None:
    handler = GetResourceExecutionContextHandler(ResourceRepository(), CredentialCipher())
    context = asyncio.run(
        handler.execute(
            GetResourceExecutionContextCommand(
                request=ResourceExecutionContextRequest(operation_id=OPERATION_ID)
            )
        )
    )

    assert context.operation_id == OPERATION_ID
    assert context.resource_id == RESOURCE_ID
    assert context.installation_id == INSTALLATION_ID
    assert context.action == "provision"
    assert context.next_attempt_at == NOW
    assert context.database_user == "app_user"
    assert context.database_name == "app_db"
    assert context.database_password is not None
    assert context.database_password.get_secret_value() == "app-password"


def test_backend_deployment_context_returns_only_authorized_database_credentials() -> None:
    deployment_id = uuid4()
    resources = ResourceRepository()
    resources.facts = replace(
        resources.facts,
        resource=replace(
            resources.facts.resource,
            status=ResourceStatus.READY,
            endpoint=ResourceEndpoint("db.internal", 5432),
            provider_id="provider-123",
        ),
    )

    class RuntimeResources(ResourceRepository):
        async def get_for_update(self, *, resource_id, project_id, shared_lock=False):
            assert resource_id == RESOURCE_ID
            assert project_id == PROJECT_ID
            return resources.facts.resource

    class Environments:
        async def get(self, *, project_id, instance_id):
            assert project_id == PROJECT_ID
            assert instance_id == resources.facts.resource.environment_id
            return SimpleNamespace(
                status=EnvironmentInstanceStatus.PREPARING,
                deployment_ids=(deployment_id,),
                ready_resource_ids=frozenset({RESOURCE_ID}),
                database_version="16",
                definition_id=resources.facts.resource.environment_id,
            )

    handler = GetDatabaseRuntimeContextHandler(
        RuntimeResources(), Environments(), CredentialCipher()
    )
    context = asyncio.run(
        handler.execute(
            GetDatabaseRuntimeContextCommand(
                request=DatabaseRuntimeContextRequest(
                    project_id=PROJECT_ID,
                    environment_id=resources.facts.resource.environment_id,
                    deployment_id=deployment_id,
                    resource_id=RESOURCE_ID,
                    target_id="local",
                    database_version="16",
                )
            )
        )
    )

    assert context.resource_id == RESOURCE_ID
    assert context.database_user == "app_user"
    assert context.database_name == "app_db"
    assert context.database_password.get_secret_value() == "app-password"
    assert not hasattr(context, "database_administrator_password")


def test_backend_applies_provisioning_result_and_ignores_duplicate_failure() -> None:
    repository = ResultRepository()
    outbox = ResultOutbox()
    handler = CompleteResourceOperationHandler(repository, outbox)
    success = result_message(OPERATION_ID)

    asyncio.run(handler.execute(CompleteResourceOperationCommand(message=success)))
    asyncio.run(
        handler.execute(
            CompleteResourceOperationCommand(message=result_message(OPERATION_ID, outcome="failed"))
        )
    )

    assert repository.facts.resource.status.value == "ready"
    assert repository.facts.resource.provider_id == "pg-1"
    assert repository.facts.operation.status == "succeeded"
    assert repository.facts.operation.attempts == 1
    assert len(repository.saved) == 1
    assert outbox.scheduled == []


def test_backend_failed_provisioning_requests_compensating_delete_once() -> None:
    repository = ResultRepository()
    outbox = ResultOutbox()
    handler = CompleteResourceOperationHandler(repository, outbox)

    asyncio.run(
        handler.execute(
            CompleteResourceOperationCommand(message=result_message(OPERATION_ID, outcome="failed"))
        )
    )

    assert repository.facts.resource.desired_state.value == "deleted"
    assert repository.facts.resource.status.value == "deleting"
    assert repository.facts.operation.status == "failed"
    assert len(outbox.scheduled) == 1
    assert outbox.scheduled[0][1] == NOW


def test_backend_confirmed_deletion_releases_capacity_and_secret_atomically() -> None:
    repository = ResultRepository(deleting=True)
    outbox = ResultOutbox()
    handler = CompleteResourceOperationHandler(repository, outbox)
    operation = repository.facts.operation

    asyncio.run(
        handler.execute(
            CompleteResourceOperationCommand(
                message=result_message(
                    operation.id,
                    action="delete",
                    generation=operation.resource_generation,
                )
            )
        )
    )

    assert repository.facts.resource.status.value == "deleted"
    assert repository.facts.operation.status == "succeeded"
    assert repository.released == [RESOURCE_ID]
    assert repository.removed_connections == [RESOURCE_ID]


def test_resource_result_rejects_incompatible_observations_and_timestamps() -> None:
    payload = {
        "operation_id": str(OPERATION_ID),
        "resource_id": str(RESOURCE_ID),
        "generation": 1,
        "action": "provision",
        "outcome": "succeeded",
        "attempt": 1,
        "occurred_at": NOW.isoformat(),
    }
    with pytest.raises(ValidationError):
        ResourceExecutionResultMessage.model_validate(payload)
    with pytest.raises(ValidationError):
        ResourceExecutionResultMessage.model_validate(
            payload
            | {
                "endpoint": {"host": "db.example.com", "port": 5432},
                "occurred_at": "2026-12-30T00:00:00",
            }
        )
