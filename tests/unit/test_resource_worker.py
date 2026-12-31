"""Worker resource execution uses only explicit Backend context and provider contracts."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from ownlayer_contracts.resources import (
    DatabaseExecutionSpecification,
    ResourceExecutionContext,
    VirtualMachineExecutionSpecification,
)
from worker.jobs.resources.contracts import (
    DatabaseExecutionClaim,
    DatabaseProvider,
    DeletionObservation,
    ResourceExecutionLease,
    ResourceProviderEndpoint,
)
from worker.jobs.resources.execute_operation import ExecuteResourceOperationJob


def context(*, action: str = "provision", kind: str = "database") -> ResourceExecutionContext:
    now = datetime.now(UTC)
    specification = (
        DatabaseExecutionSpecification(
            kind="database",
            template_id="postgres",
            version="16",
            target_id="local",
            size_id="small",
            cpu_millis=500,
            memory_bytes=1024**3,
            storage_bytes=8 * 1024**3,
        )
        if kind == "database"
        else VirtualMachineExecutionSpecification(
            kind="virtual_machine",
            template_id="virtual-machine",
            version="2023.1",
            target_id="local",
            size_id="small",
            cpu_millis=1000,
            memory_bytes=2 * 1024**3,
            storage_bytes=8 * 1024**3,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        )
    )
    credentials = action != "delete" and kind == "database"
    return ResourceExecutionContext(
        operation_id=uuid4(),
        resource_id=uuid4(),
        installation_id=uuid4(),
        generation=1,
        attempt=0,
        next_attempt_at=now,
        deadline_at=now + timedelta(minutes=10),
        action=action,
        target_id="local",
        specification=specification,
        database_user="u_0123456789abcdefabcd" if credentials else None,
        database_name="db_0123456789abcdefabcd" if credentials else None,
        database_password="app-password" if credentials else None,
        database_administrator_password="admin-password" if credentials else None,
    )


class ContextReader:
    def __init__(self, value: ResourceExecutionContext) -> None:
        self.value = value
        self.requested = None

    async def get(self, request):
        self.requested = request
        return self.value


class Repository:
    def __init__(self, operation_id) -> None:
        self.operation_id = operation_id
        self.lease = None
        self.accepted = []
        self.results = []
        self.finish_result = True

    async def accept(self, value):
        self.accepted.append(value)
        return True

    async def claim(self, operation_id):
        assert operation_id == self.operation_id
        self.lease = ResourceExecutionLease(
            operation_id=operation_id,
            resource_id=uuid4(),
            installation_id=uuid4(),
            generation=1,
            action="provision",
            target_id="local",
            specification=context().specification,
            provider_id=None,
            attempt=1,
            claim_token=uuid4(),
            deadline_at=datetime.now(UTC) + timedelta(minutes=5),
        )
        return self.lease

    async def heartbeat(self, execution):
        return True

    async def finish(self, execution, **result):
        self.results.append((execution, result))
        return self.finish_result

    async def recover_due(self, *, limit=100):
        return 0


class Provider(DatabaseProvider):
    def __init__(self, *, failure: bool = False, inspected_endpoint=None) -> None:
        self.failure = failure
        self.inspected_endpoint = inspected_endpoint
        self.claims = []

    def close(self) -> None:
        pass

    async def discover(self, installation_id):
        return ()

    async def provision(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint:
        self.claims.append(claim)
        if self.failure:
            from worker.jobs.resources.contracts import ProviderFailure

            raise ProviderFailure("provider_unavailable", uncertain=True)
        return ResourceProviderEndpoint("db.internal", 5432, "provider-123")

    async def delete(self, claim: DatabaseExecutionClaim) -> DeletionObservation:
        self.claims.append(claim)
        return DeletionObservation(absent=True, observed_owned_object=True)

    async def inspect(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint | None:
        self.claims.append(claim)
        return self.inspected_endpoint


def test_job_reads_authorized_context_and_publishes_safe_success_observation() -> None:
    value = context()
    repository = Repository(value.operation_id)
    reader = ContextReader(value)
    provider = Provider()
    job = ExecuteResourceOperationJob(repository, reader, {"local": provider})

    assert asyncio.run(job.execute(value.operation_id)) is True
    assert reader.requested.operation_id == value.operation_id
    assert repository.accepted == [value]
    assert provider.claims[0].credentials.password == "app-password"
    assert repository.results[0][1]["outcome"] == "succeeded"
    assert repository.results[0][1]["endpoint"].provider_id == "provider-123"


def test_job_publishes_deletion_observation_without_customer_credentials() -> None:
    value = context(action="delete")
    repository = Repository(value.operation_id)
    provider = Provider()
    job = ExecuteResourceOperationJob(repository, ContextReader(value), {"local": provider})

    assert asyncio.run(job.execute(value.operation_id)) is True
    assert provider.claims[0].credentials is None
    assert repository.results[0][1]["provider_absent"] is True
    assert repository.results[0][1]["outcome"] == "succeeded"


def test_job_reconciles_database_provider_state_without_provisioning_again() -> None:
    value = context(action="reconcile")
    repository = Repository(value.operation_id)
    endpoint = ResourceProviderEndpoint("db.internal", 5432, "provider-123")
    provider = Provider(inspected_endpoint=endpoint)
    job = ExecuteResourceOperationJob(repository, ContextReader(value), {"local": provider})

    assert asyncio.run(job.execute(value.operation_id)) is True
    assert len(provider.claims) == 1
    assert repository.results[0][1]["outcome"] == "succeeded"
    assert repository.results[0][1]["endpoint"].provider_id == "provider-123"


def test_job_does_not_run_provider_for_unconfigured_target() -> None:
    value = context()
    repository = Repository(value.operation_id)
    job = ExecuteResourceOperationJob(repository, ContextReader(value), {})

    assert asyncio.run(job.execute(value.operation_id)) is True
    assert repository.results[0][1]["outcome"] == "failed"
    assert repository.results[0][1]["error_code"] == "target_unavailable"


def test_job_does_not_report_success_when_execution_claim_is_fenced() -> None:
    value = context()
    repository = Repository(value.operation_id)
    repository.finish_result = False
    provider = Provider()
    job = ExecuteResourceOperationJob(repository, ContextReader(value), {"local": provider})

    assert asyncio.run(job.execute(value.operation_id)) is False
    assert provider.claims
