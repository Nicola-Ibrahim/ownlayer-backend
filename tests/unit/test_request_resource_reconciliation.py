import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.dialects import postgresql

from hub.application.resources.request_reconciliation import (
    RequestResourceReconciliationCommand,
    RequestResourceReconciliationHandler,
)
from hub.domain.resources.lease import ResourceLease
from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.resource import (
    DesiredState,
    Resource,
    ResourceEndpoint,
    ResourceName,
    ResourceStatus,
)
from hub.domain.resources.specification import DatabaseSpecification
from hub.infra.persistence.resources.repository import SQLAlchemyResourceRepository
from ownlayer_contracts.resources import (
    ProviderResourceObservation,
    ResourceReconciliationRequest,
)
from worker.jobs.resources.reconciliation import RequestResourceReconciliationJob


def ready_resource(now: datetime) -> Resource:
    return Resource(
        id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("test-database"),
        specification=DatabaseSpecification(
            "postgres", "16", "local", "small", 500, 512 * 1024**2, 1024**3
        ),
        lease=ResourceLease(now, now + timedelta(hours=1), 7200),
        desired_state=DesiredState.RUNNING,
        status=ResourceStatus.READY,
        revision=2,
        generation=1,
        endpoint=ResourceEndpoint("127.0.0.1", 5432),
    )


class ReconciliationRepository:
    def __init__(self, resource: Resource, now: datetime) -> None:
        self.resource = resource
        self.now = now
        self.operation: ResourceOperation | None = None
        self.targets: tuple[str, ...] = ()

    async def find_reconciliation_candidates(self, *, observations, limit):
        self.targets = tuple(item.target_id for item in observations)
        return ((self.resource.project_id, self.resource.id),)

    async def get_for_update(self, *, resource_id, project_id):
        assert (resource_id, project_id) == (self.resource.id, self.resource.project_id)
        return self.resource

    async def current_time(self):
        return self.now

    async def load_reconciliation_operation(self, *, resource_id, resource_generation):
        assert (resource_id, resource_generation) == (self.resource.id, self.resource.generation)
        return self.operation

    async def save_reconciliation(self, resource, operation):
        self.resource = resource
        self.operation = operation

    async def load_deletion_operation(self, *, resource_id, resource_generation):
        return None

    async def save_deletion(self, resource, operation):
        self.resource = resource
        self.operation = operation


class Outbox:
    def __init__(self) -> None:
        self.messages = []

    async def schedule(self, message, *, available_at):
        self.messages.append((message, available_at))


def test_backend_reconciliation_is_durable_and_throttled() -> None:
    async def exercise() -> None:
        now = datetime.now(UTC)
        repository = ReconciliationRepository(ready_resource(now), now)
        outbox = Outbox()
        handler = RequestResourceReconciliationHandler(repository, outbox)
        command = RequestResourceReconciliationCommand(
            request=ResourceReconciliationRequest(
                observations=(ProviderResourceObservation(target_id="local", resource_ids=()),)
            )
        )

        accepted = await handler.execute(command)
        assert accepted.operations_requested == 1
        assert repository.operation is not None
        assert repository.operation.action == "reconcile"
        assert len(outbox.messages) == 1
        assert repository.targets == ("local",)

        completed = repository.operation.complete_from_worker(now=now, attempt=1)
        repository.operation = completed
        repository.now = now + timedelta(minutes=1)
        throttled = await handler.execute(command)
        assert throttled.operations_requested == 0
        assert len(outbox.messages) == 1

        repository.now = now + timedelta(minutes=5)
        requeued = await handler.execute(command)
        assert requeued.operations_requested == 1
        assert repository.operation is not None
        assert repository.operation.id == completed.id
        assert repository.operation.status == "pending"
        assert len(outbox.messages) == 2

    asyncio.run(exercise())


def test_backend_reopens_cleanup_when_a_deleted_provider_resource_reappears() -> None:
    async def exercise() -> None:
        now = datetime.now(UTC)
        deleted = (
            ready_resource(now)
            .request_deletion()
            .confirm_deletion(
                now=now + timedelta(seconds=1),
                provider_absent=True,
                outstanding_provider_operations=False,
            )
        )
        repository = ReconciliationRepository(deleted, now + timedelta(seconds=2))
        outbox = Outbox()
        handler = RequestResourceReconciliationHandler(repository, outbox)
        command = RequestResourceReconciliationCommand(
            request=ResourceReconciliationRequest(
                observations=(
                    ProviderResourceObservation(target_id="local", resource_ids=(deleted.id,)),
                )
            )
        )

        result = await handler.execute(command)

        assert result.operations_requested == 1
        assert repository.resource.status is ResourceStatus.DELETING
        assert repository.operation is not None
        assert repository.operation.action == "delete"
        assert repository.operation.resource_generation == repository.resource.generation
        assert len(outbox.messages) == 1

    asyncio.run(exercise())


def test_worker_requests_reconciliation_only_for_its_configured_targets(monkeypatch) -> None:
    class Provider:
        async def discover(self, installation_id):
            assert installation_id == INSTALLATION_ID
            return (RESOURCE_ID,)

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, *, json, headers):
            self.url = url
            self.json = json
            self.headers = headers
            return httpx.Response(200, request=httpx.Request("POST", url))

    client = Client()
    monkeypatch.setattr(
        "worker.jobs.resources.reconciliation.httpx.AsyncClient",
        lambda **_: client,
    )

    async def exercise() -> None:
        job = RequestResourceReconciliationJob(
            "http://backend/",
            SecretStr("worker-secret"),
            INSTALLATION_ID,
            {"local": Provider(), "aws-rds": Provider()},
        )
        await job.execute()

    asyncio.run(exercise())
    assert client.url == "http://backend/internal/resource-operations/reconcile"
    assert client.json == {
        "observations": [
            {"target_id": "aws-rds", "resource_ids": [str(RESOURCE_ID)]},
            {"target_id": "local", "resource_ids": [str(RESOURCE_ID)]},
        ]
    }
    assert client.headers == {"Authorization": "Bearer worker-secret"}


def test_reconciliation_request_accepts_strict_json_array_and_rejects_bad_target() -> None:
    resource_id = uuid4()
    request = ResourceReconciliationRequest.model_validate(
        {"observations": [{"target_id": "local", "resource_ids": [str(resource_id)]}]}
    )
    assert request.observations[0].target_id == "local"
    assert request.observations[0].resource_ids == (resource_id,)
    with pytest.raises(ValueError):
        ResourceReconciliationRequest.model_validate(
            {"observations": [{"target_id": "../external", "resource_ids": []}]}
        )
    with pytest.raises(ValueError):
        ResourceReconciliationRequest.model_validate(
            {"observations": [{"target_id": "local", "resource_ids": ["malformed"]}]}
        )


def test_backend_reconciliation_candidate_query_is_postgresql_compilable(monkeypatch) -> None:
    class Session:
        async def execute(self, statement):
            self.sql = str(statement.compile(dialect=postgresql.dialect()))
            return []

    session = Session()
    now = datetime.now(UTC)

    async def current_time(*_, **__):
        return now

    monkeypatch.setattr("hub.infra.persistence.resources.repository.database_now", current_time)

    async def exercise() -> None:
        repository = SQLAlchemyResourceRepository(session)
        candidates = await repository.find_reconciliation_candidates(
            observations=(ProviderResourceObservation(target_id="local", resource_ids=(uuid4(),)),),
            limit=100,
        )
        assert candidates == ()

    asyncio.run(exercise())
    assert "NOT IN" in session.sql
    assert "NOT (EXISTS" in session.sql


INSTALLATION_ID = uuid4()
RESOURCE_ID = uuid4()
