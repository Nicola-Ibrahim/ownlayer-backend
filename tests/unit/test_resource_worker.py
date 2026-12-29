"""Worker orchestration checks with isolated queue/provider fakes."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.environments.instance import EnvironmentDependency, EnvironmentInstance
from hub.domain.projects.environment import Environment, EnvironmentName
from hub.domain.resources.operation import OperationRetryPolicy, ResourceOperation
from hub.domain.resources.resource import Resource, ResourceEndpoint, ResourceName
from hub.domain.resources.specification import (
    DatabaseSpecification,
    VirtualMachineSpecification,
)
from shared.database_credentials import DatabaseCredentials
from worker.jobs.resources.contracts import (
    ComputeExecutionClaim,
    ComputeProvider,
    DatabaseExecutionClaim,
    DatabaseProvider,
    DeletionObservation,
    ExpiredResourceCandidate,
    ProviderFailure,
    ResourceClaimCandidate,
    ResourceDeletionCandidate,
    ResourceExecutionClaim,
    ResourceOperationCandidate,
    ResourceProviderEndpoint,
    ResourceReconciliationCandidate,
)
from worker.jobs.resources.execute_operation import (
    ExecuteResourceOperationJob,
)
from worker.jobs.resources.expiration import ExpireResourceLeasesJob
from worker.jobs.resources.reconciliation import ReconcileResourceProvidersJob


def job(action: str = "provision", target_id: str = "local") -> ResourceExecutionClaim:
    return ResourceExecutionClaim(
        operation_id=uuid4(),
        resource_id=uuid4(),
        installation_id=uuid4(),
        generation=2 if action == "delete" else 1,
        claim_token=uuid4(),
        action=action,
        target_id=target_id,
        specification=DatabaseSpecification(
            "postgres", "16", target_id, "small", 500, 512 * 1024 * 1024, 1024**3
        ),
        credentials=(
            None
            if action == "delete"
            else DatabaseCredentials("user", "database", "secret", "admin-secret")
        ),
    )


def test_resource_execution_claim_target_matches_typed_resource_specification():
    with pytest.raises(ValueError, match="Resource execution claim is invalid"):
        ResourceExecutionClaim(
            operation_id=uuid4(),
            resource_id=uuid4(),
            installation_id=uuid4(),
            generation=1,
            claim_token=uuid4(),
            action="provision",
            target_id="local",
            specification=DatabaseSpecification(
                "postgres", "16", "another-target", "small", 500, 512 * 1024**2, 1024**3
            ),
            credentials=DatabaseCredentials("user", "database", "password", "admin"),
        )


def test_resource_execution_claim_rejects_unknown_provider_action():
    with pytest.raises(ValueError, match="Resource execution claim is invalid"):
        job("restart")


def test_virtual_machine_job_does_not_require_database_credentials():
    virtual_machine_job = replace(
        job(target_id="aws-vm"),
        target_id="aws-vm",
        specification=VirtualMachineSpecification(
            "virtual-machine",
            "al2023",
            "aws-vm",
            "t3.small",
            2000,
            2 * 1024**3,
            32 * 1024**3,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        ),
        credentials=None,
    )

    assert virtual_machine_job.credentials is None
    assert virtual_machine_job.specification.template_id == "virtual-machine"


def test_provider_jobs_reject_a_specification_for_the_wrong_capability():
    database_job = job()
    virtual_machine_job = replace(
        database_job,
        target_id="aws-vm",
        specification=VirtualMachineSpecification(
            "virtual-machine",
            "al2023",
            "aws-vm",
            "t3.small",
            2000,
            2 * 1024**3,
            32 * 1024**3,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        ),
        credentials=None,
    )

    database_provider_job = DatabaseExecutionClaim.from_execution_claim(database_job)
    compute_provider_job = ComputeExecutionClaim.from_execution_claim(virtual_machine_job)
    assert database_provider_job.specification is database_job.specification
    assert compute_provider_job.specification is virtual_machine_job.specification
    with pytest.raises(ValueError, match="database specification"):
        DatabaseExecutionClaim.from_execution_claim(virtual_machine_job)
    with pytest.raises(ValueError, match="virtual-machine specification"):
        ComputeExecutionClaim.from_execution_claim(database_job)


def make_worker(queue, provider, guard):
    return ExecuteResourceOperationJob(
        queue,
        {"local": provider},
        guard,
        OperationRetryPolicy(),
        CredentialGenerator(),
    )


class CredentialGenerator:
    calls = 0

    def generate(self) -> DatabaseCredentials:
        self.calls += 1
        return DatabaseCredentials("worker", "worker", "password", "admin-password")


class Queue:
    def __init__(self, claimed: ResourceExecutionClaim | None) -> None:
        self.claimed = claimed
        self.calls: list[tuple] = []
        self.claim_candidate_value: ResourceClaimCandidate | None = None
        self.expired_candidates: tuple[ExpiredResourceCandidate, ...] = ()
        self.operation_candidate_value: ResourceOperationCandidate | None = None
        self.environment_candidates = ()
        self.include_environment = False
        self.reconciliation_candidate_values: tuple[ResourceReconciliationCandidate, ...] = ()

    async def find_expired_resources(self):
        self.calls.append(("find_expired_resources",))
        return self.expired_candidates

    async def schedule_deletion(self, **kwargs):
        self.calls.append(("schedule_deletion", kwargs))
        return True

    async def claim_candidate(self, *, operation_id=None, action=None):
        self.calls.append(("claim_candidate", operation_id, action))
        if self.claim_candidate_value is not None:
            return self.claim_candidate_value
        if self.claimed is None or (
            operation_id is not None and operation_id != self.claimed.operation_id
        ):
            return None
        if action is not None and action != self.claimed.action:
            return None
        now = datetime.now(UTC)
        resource = Resource.request(
            resource_id=self.claimed.resource_id,
            project_id=uuid4(),
            environment_id=uuid4(),
            owner_id=uuid4(),
            installation_id=self.claimed.installation_id,
            name=ResourceName("temporary-db"),
            specification=self.claimed.specification,
            now=now - timedelta(minutes=5),
            ttl_seconds=3600,
            max_lifetime_seconds=86400,
        )
        if self.claimed.action == "reconcile":
            resource = resource.start_provisioning().confirm_provisioning(
                ResourceEndpoint("127.0.0.1", 54321)
            )
            operation = ResourceOperation.reconciliation_requested(
                operation_id=self.claimed.operation_id,
                resource_id=resource.id,
                generation=resource.generation,
                now=now - timedelta(minutes=1),
            )
        elif self.claimed.action == "delete":
            resource = resource.request_deletion()
            operation = ResourceOperation.deletion_requested(
                operation_id=self.claimed.operation_id,
                resource_id=resource.id,
                generation=resource.generation,
                now=now - timedelta(minutes=1),
            )
        else:
            operation = ResourceOperation.provisioning_requested(
                operation_id=self.claimed.operation_id,
                resource_id=resource.id,
                generation=resource.generation,
                now=now - timedelta(minutes=1),
            )
        return ResourceClaimCandidate(resource, operation, None, now)

    async def get_resource_credentials(self, resource_id):
        self.calls.append(("get_resource_credentials", resource_id))
        if self.claimed is not None and self.claimed.action == "reconcile":
            return self.claimed.credentials
        return None

    async def persist_claim(self, **kwargs):
        self.calls.append(("persist_claim", kwargs))
        return True

    async def persist_claim_transition(self, **kwargs):
        self.calls.append(("persist_claim_transition", kwargs))
        return True

    async def persist_heartbeat(self, **kwargs):
        self.calls.append(("persist_heartbeat", kwargs))
        return False

    async def operation_candidate(self, claimed: ResourceExecutionClaim):
        self.calls.append(("operation_candidate", claimed))
        if self.operation_candidate_value is not None:
            return self.operation_candidate_value
        now = datetime.now(UTC)
        resource = Resource.request(
            resource_id=claimed.resource_id,
            project_id=uuid4(),
            environment_id=uuid4(),
            owner_id=uuid4(),
            installation_id=claimed.installation_id,
            name=ResourceName("temporary-db"),
            specification=DatabaseSpecification(
                "postgres", "1", "local", "small", 500, 512 * 1024**2, 1024**3
            ),
            now=now - timedelta(minutes=5),
            ttl_seconds=3600,
            max_lifetime_seconds=86400,
        )
        if claimed.action == "reconcile":
            resource = resource.start_provisioning().confirm_provisioning(
                ResourceEndpoint("127.0.0.1", 54321)
            )
        elif claimed.action == "delete":
            resource = resource.request_deletion()
        else:
            resource = resource.start_provisioning()
        operation = ResourceOperation(
            id=claimed.operation_id,
            resource_id=claimed.resource_id,
            resource_generation=claimed.generation,
            action=claimed.action,
            status="running",
            attempts=1,
            next_attempt_at=now - timedelta(minutes=1),
            deadline_at=now + timedelta(minutes=5),
            claim_token=claimed.claim_token,
            claim_expires_at=now + timedelta(seconds=30),
            heartbeat_at=now - timedelta(seconds=1),
        )
        return ResourceOperationCandidate(resource, operation, None, now)

    async def persist_ready(self, **kwargs):
        self.calls.append(("persist_ready", kwargs))
        return True

    async def environment_readiness_candidates(self, resource):
        self.calls.append(("environment_readiness_candidates", resource.id))
        if self.include_environment:
            now = datetime.now(UTC) - timedelta(minutes=1)
            environment_id = uuid4()
            return (
                EnvironmentInstance.request(
                    instance_id=environment_id,
                    project_id=resource.project_id,
                    definition=Environment(
                        uuid4(), resource.project_id, EnvironmentName("preview")
                    ),
                    owner_id=uuid4(),
                    source_repository_id=None,
                    source_revision=None,
                    resources=(
                        EnvironmentDependency(resource.id, resource.project_id, environment_id),
                    ),
                    deployments=(),
                    now=now,
                    expires_at=now + timedelta(hours=1),
                ),
            )
        return self.environment_candidates

    async def deletion_candidate(self, claimed: ResourceExecutionClaim):
        candidate = await self.operation_candidate(claimed)
        return ResourceDeletionCandidate(
            candidate.resource,
            candidate.operation,
            (),
            candidate.observed_at,
        )

    async def persist_deletion(self, **kwargs):
        self.calls.append(("persist_deletion", kwargs))
        return True

    async def persist_failure(self, **kwargs):
        self.calls.append(("persist_failure", kwargs))
        return True

    async def persist_cancellation(self, **kwargs):
        self.calls.append(("persist_cancellation", kwargs))
        return True

    async def record_provider_orphans(self, resource_ids):
        self.calls.append(("record_provider_orphans", resource_ids))

    async def reconciliation_candidates(self, *, target_id, resource_ids):
        self.calls.append(("reconciliation_candidates", target_id, resource_ids))
        return self.reconciliation_candidate_values

    async def persist_reconciliation(self, **kwargs):
        self.calls.append(("persist_reconciliation", kwargs))
        return True


class SourceControlProvider(DatabaseProvider, ComputeProvider):
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.endpoint = ResourceProviderEndpoint("127.0.0.1", 54321)
        self.observation = DeletionObservation(absent=True, observed_owned_object=True)
        self.error: ProviderFailure | None = None
        self.discovered: tuple = ()

    async def provision(self, claimed: ResourceExecutionClaim) -> ResourceProviderEndpoint:
        self.calls.append(("provision", claimed))
        if self.error:
            raise self.error
        return self.endpoint

    async def inspect(self, claimed: ResourceExecutionClaim) -> ResourceProviderEndpoint | None:
        self.calls.append(("inspect", claimed))
        return self.endpoint

    async def delete(self, claimed: ResourceExecutionClaim) -> DeletionObservation:
        self.calls.append(("delete", claimed))
        return self.observation

    async def discover(self, installation_id):
        self.calls.append(("discover", installation_id))
        return self.discovered

    def close(self) -> None:
        pass


def allow_guard():
    @asynccontextmanager
    async def guard(_resource_id):
        yield True

    return guard


def test_virtual_machine_claim_does_not_generate_database_credentials():
    virtual_machine_job = replace(
        job(target_id="aws-vm"),
        target_id="aws-vm",
        specification=VirtualMachineSpecification(
            "virtual-machine",
            "al2023",
            "aws-vm",
            "t3.small",
            2000,
            2048**3,
            32 * 1024**3,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        ),
        credentials=None,
    )
    credential_generator = CredentialGenerator()
    worker = ExecuteResourceOperationJob(
        Queue(virtual_machine_job),
        {"aws-vm": SourceControlProvider()},
        allow_guard(),
        OperationRetryPolicy(),
        credential_generator,
    )

    claimed = asyncio.run(worker._claim_operation())

    assert claimed is not None
    assert claimed.specification == virtual_machine_job.specification
    assert claimed.credentials is None
    assert credential_generator.calls == 0


def test_worker_applies_due_policy_after_locked_candidate_is_loaded():
    claimed = job()
    queue = Queue(claimed)
    candidate = asyncio.run(queue.claim_candidate(operation_id=claimed.operation_id))
    assert candidate is not None
    queue.calls.clear()
    queue.claim_candidate_value = replace(
        candidate,
        operation=replace(
            candidate.operation,
            next_attempt_at=candidate.observed_at + timedelta(seconds=30),
        ),
    )
    worker = make_worker(queue, SourceControlProvider(), allow_guard())

    result = asyncio.run(worker._claim_operation(claimed.operation_id))

    assert result is None
    assert [call[0] for call in queue.calls] == ["claim_candidate"]


def test_worker_heartbeat_uses_operation_domain_transition(monkeypatch: pytest.MonkeyPatch):
    claimed = job()
    queue = Queue(claimed)
    candidate = asyncio.run(queue.operation_candidate(claimed))
    queue.operation_candidate_value = candidate
    queue.calls.clear()

    async def no_wait(_duration: int) -> None:
        return

    monkeypatch.setattr("worker.jobs.resources.execute_operation.asyncio.sleep", no_wait)
    worker = make_worker(queue, SourceControlProvider(), allow_guard())

    asyncio.run(worker._heartbeat(claimed))

    assert len(queue.calls) == 2
    assert queue.calls[0][0] == "operation_candidate"
    _, heartbeat = queue.calls[1]
    renewed = heartbeat["operation"]
    assert renewed.heartbeat_at == candidate.observed_at
    assert renewed.claim_expires_at == candidate.observed_at + timedelta(seconds=30)


def test_tick_claims_and_provisions_only_after_fence():
    claimed = job()
    queue = Queue(claimed)
    provider = SourceControlProvider()

    assert asyncio.run(make_worker(queue, provider, allow_guard()).execute())
    assert [call[0] for call in queue.calls] == [
        "claim_candidate",
        "claim_candidate",
        "get_resource_credentials",
        "persist_claim",
        "operation_candidate",
        "operation_candidate",
        "environment_readiness_candidates",
        "persist_ready",
    ]
    assert [call[0] for call in provider.calls] == ["provision"]
    assert queue.calls[-1][1]["resource"].status.value == "ready"
    assert queue.calls[-1][1]["resource"].endpoint.host == provider.endpoint.host


def test_worker_applies_resource_readiness_to_associated_environment_domain_state():
    claimed = job()
    queue = Queue(claimed)
    queue.include_environment = True

    assert asyncio.run(make_worker(queue, SourceControlProvider(), allow_guard()).execute())

    (expected,) = queue.calls[-1][1]["expected_environments"]
    (updated,) = queue.calls[-1][1]["environments"]
    assert updated.id == expected.id
    assert updated.ready_resource_ids == frozenset(expected.resource_ids)
    assert updated.status.value == "ready"
    assert updated.version == expected.version + 1


def test_worker_selects_the_operator_configured_target_provider():
    claimed = job(target_id="region_eu_1")
    queue = Queue(claimed)
    provider = SourceControlProvider()
    worker = ExecuteResourceOperationJob(
        queue,
        {"region_eu_1": provider},
        allow_guard(),
        OperationRetryPolicy(),
        CredentialGenerator(),
    )

    assert asyncio.run(worker.execute(claimed.operation_id))
    assert [call[0] for call in provider.calls] == ["provision"]


def test_process_claims_only_the_requested_operation():
    claimed = job()
    queue = Queue(claimed)
    provider = SourceControlProvider()

    assert asyncio.run(make_worker(queue, provider, allow_guard()).execute(claimed.operation_id))
    assert queue.calls[0] == ("claim_candidate", claimed.operation_id, None)


def test_database_reconciliation_uses_idempotent_provider_ensure_and_delete_records_observation():
    reconcile = job("reconcile")
    queue = Queue(reconcile)
    provider = SourceControlProvider()
    worker = make_worker(queue, provider, allow_guard())

    assert asyncio.run(worker.execute())
    assert [call[0] for call in provider.calls] == ["provision"]
    assert queue.calls[-1][0] == "persist_ready"

    deletion = job("delete")
    queue = Queue(deletion)
    provider = SourceControlProvider()
    assert asyncio.run(make_worker(queue, provider, allow_guard()).execute())
    assert [call[0] for call in provider.calls] == ["delete"]
    assert queue.calls[-1][0] == "persist_deletion"
    assert queue.calls[-1][1]["release_reservation"] is True
    assert queue.calls[-1][1]["delete_resource_credentials"] is True


def test_unconfirmed_deletion_keeps_reservation_and_credentials():
    deletion = job("delete")
    queue = Queue(deletion)
    provider = SourceControlProvider()
    provider.observation = DeletionObservation(absent=False, observed_owned_object=True)

    assert asyncio.run(make_worker(queue, provider, allow_guard()).execute())

    persistence = queue.calls[-1][1]
    assert persistence["release_reservation"] is False
    assert persistence["delete_resource_credentials"] is False


def test_confirmed_absence_cancels_never_started_provisioning_operation():
    deletion = job("delete")
    queue = Queue(deletion)
    operation_candidate = asyncio.run(queue.operation_candidate(deletion))
    assert operation_candidate is not None
    now = operation_candidate.observed_at
    pending_provision = ResourceOperation.provisioning_requested(
        operation_id=uuid4(),
        resource_id=operation_candidate.resource.id,
        generation=operation_candidate.resource.generation - 1,
        now=now - timedelta(minutes=1),
    )
    candidate = ResourceDeletionCandidate(
        operation_candidate.resource,
        operation_candidate.operation,
        (pending_provision,),
        now,
    )

    async def deletion_candidate(_job):
        return candidate

    queue.deletion_candidate = deletion_candidate
    worker = make_worker(queue, SourceControlProvider(), allow_guard())

    asyncio.run(
        worker._record_deleted(
            deletion,
            DeletionObservation(absent=True, observed_owned_object=False),
        )
    )

    persisted = queue.calls[-1][1]
    assert persisted["cancelled_operations"] == (
        pending_provision.cancel(now, provider_outcome_uncertain=None),
    )
    assert persisted["operation"].status == "succeeded"
    assert persisted["resource"].status.value == "deleted"
    assert persisted["release_reservation"] is True


def test_absent_provider_observation_preserves_uncertain_provisioning_outcome():
    deletion = job("delete")
    queue = Queue(deletion)
    operation_candidate = asyncio.run(queue.operation_candidate(deletion))
    assert operation_candidate is not None
    now = operation_candidate.observed_at
    uncertain_provision = replace(
        ResourceOperation.provisioning_requested(
            operation_id=uuid4(),
            resource_id=operation_candidate.resource.id,
            generation=operation_candidate.resource.generation - 1,
            now=now - timedelta(minutes=1),
        ),
        provider_outcome_uncertain=True,
    )
    candidate = ResourceDeletionCandidate(
        operation_candidate.resource,
        operation_candidate.operation,
        (uncertain_provision,),
        now,
    )

    async def deletion_candidate(_job):
        return candidate

    queue.deletion_candidate = deletion_candidate
    worker = make_worker(queue, SourceControlProvider(), allow_guard())

    asyncio.run(
        worker._record_deleted(
            deletion,
            DeletionObservation(absent=True, observed_owned_object=False),
        )
    )

    persisted = queue.calls[-1][1]
    cancelled = persisted["cancelled_operations"][0]
    assert cancelled.status == "cancelled"
    assert cancelled.provider_outcome_uncertain is True
    assert persisted["operation"].status == "pending"
    assert persisted["resource"].status.value == "cleanup_failed"
    assert persisted["release_reservation"] is False


def test_confirmed_resource_deletion_updates_associated_environment_state():
    deletion = job("delete")
    queue = Queue(deletion)
    observed = asyncio.run(queue.operation_candidate(deletion))
    assert observed is not None
    observed = replace(
        observed,
        operation=replace(
            observed.operation,
            claim_expires_at=observed.observed_at + timedelta(minutes=5),
        ),
    )
    queue.operation_candidate_value = observed
    environment_id = uuid4()
    resource_dependency = EnvironmentDependency(
        deletion.resource_id, observed.resource.project_id, environment_id
    )
    environment = EnvironmentInstance.request(
        instance_id=environment_id,
        project_id=observed.resource.project_id,
        definition=Environment(uuid4(), observed.resource.project_id, EnvironmentName("preview")),
        owner_id=uuid4(),
        source_repository_id=None,
        source_revision=None,
        resources=(resource_dependency,),
        deployments=(),
        now=observed.observed_at - timedelta(minutes=1),
        expires_at=observed.observed_at + timedelta(hours=1),
    ).request_cleanup(now=observed.observed_at)

    async def deletion_candidate(_job):
        candidate = await Queue.operation_candidate(queue, deletion)
        assert candidate is not None
        return ResourceDeletionCandidate(
            candidate.resource,
            candidate.operation,
            (),
            candidate.observed_at,
            (environment,),
        )

    queue.deletion_candidate = deletion_candidate
    provider = SourceControlProvider()

    asyncio.run(
        make_worker(queue, provider, allow_guard())._record_deleted(deletion, provider.observation)
    )
    persisted_environment = queue.calls[-1][1]["environments"][0]
    assert queue.calls[-1][1]["resource"].status.value == "deleted"
    assert persisted_environment.id == environment.id
    assert persisted_environment.status.value == "deleted"
    assert persisted_environment.pending_resource_cleanup_ids == frozenset()


def test_resource_readiness_requests_preview_handoff_in_application_orchestration():
    claimed = job()
    queue = Queue(claimed)
    candidate = asyncio.run(queue.operation_candidate(claimed))
    assert candidate is not None
    now = candidate.observed_at
    project_id, environment_id, repository_id, build_id = (uuid4() for _ in range(4))
    resource = replace(
        candidate.resource,
        project_id=project_id,
        environment_id=environment_id,
    )
    candidate = replace(candidate, resource=resource)
    queue.operation_candidate_value = candidate
    specification = DeploymentSpecification(
        service_name="preview",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(500, 512 * 1024 * 1024),
        dependencies=(),
        environment=(),
        preview_enabled=True,
        preview_lifetime_hours=4,
        target_id="runtime",
    )
    environment = EnvironmentInstance.request(
        instance_id=environment_id,
        project_id=project_id,
        definition=Environment(uuid4(), project_id, EnvironmentName("preview")),
        owner_id=uuid4(),
        source_repository_id=repository_id,
        source_revision=SourceRevision("a" * 40),
        build_id=build_id,
        pull_request_number=42,
        deployment_specification=specification,
        resources=(EnvironmentDependency(resource.id, project_id, environment_id),),
        deployments=(),
        now=now - timedelta(minutes=2),
        expires_at=now + timedelta(hours=4),
    ).start_build(generation=1, now=now - timedelta(minutes=1))
    environment = environment.confirm_build_ready(build_id=build_id, now=now - timedelta(seconds=1))
    queue.environment_candidates = (environment,)

    asyncio.run(
        make_worker(queue, SourceControlProvider(), allow_guard())._record_ready(
            claimed, ResourceProviderEndpoint("127.0.0.1", 54321)
        )
    )

    persistence = queue.calls[-1][1]
    assert persistence["environments"][0].preview_deployment_is_ready
    assert persistence["preview_handoffs"] == ((environment_id, build_id),)


def test_busy_guard_and_provider_errors_are_persisted_without_leaking_details():
    claimed = job()
    queue = Queue(claimed)
    provider = SourceControlProvider()

    @asynccontextmanager
    async def busy_guard(_resource_id):
        yield False

    assert asyncio.run(make_worker(queue, provider, busy_guard).execute())
    assert provider.calls == []
    failed = queue.calls[-1]
    assert failed[0] == "persist_failure"
    assert failed[1]["operation"].provider_outcome_uncertain is True

    queue = Queue(claimed)
    provider = SourceControlProvider()
    provider.error = ProviderFailure("sanitized", uncertain=True)
    assert asyncio.run(make_worker(queue, provider, allow_guard()).execute())
    assert queue.calls[-1][0] == "persist_failure"
    assert queue.calls[-1][1]["operation"].error_code == "sanitized"


def test_empty_queue_does_not_start_provider():
    queue = Queue(None)
    provider = SourceControlProvider()
    assert not asyncio.run(make_worker(queue, provider, allow_guard()).execute())
    assert queue.calls == [
        ("claim_candidate", None, "delete"),
        ("claim_candidate", None, None),
    ]
    assert provider.calls == []


def test_reconciliation_discovers_provider_state_before_opening_queue_reconciliation():
    installation_id = uuid4()
    resource_ids = (uuid4(), uuid4())
    queue = Queue(None)
    provider = SourceControlProvider()
    provider.discovered = resource_ids

    asyncio.run(
        ReconcileResourceProvidersJob(queue, {"local": provider}, installation_id).execute()
    )

    assert provider.calls == [("discover", installation_id)]
    assert queue.calls == [
        ("record_provider_orphans", resource_ids),
        ("reconciliation_candidates", "local", resource_ids),
    ]


def test_reconciliation_scopes_each_candidate_query_to_its_provider_target():
    installation_id = uuid4()
    queue = Queue(None)
    docker = SourceControlProvider()
    ec2 = SourceControlProvider()
    docker.discovered = (uuid4(),)
    ec2.discovered = (uuid4(),)
    worker = ReconcileResourceProvidersJob(queue, {"local": docker, "aws-vm": ec2}, installation_id)

    asyncio.run(worker.execute())

    assert ("reconciliation_candidates", "local", docker.discovered) in queue.calls
    assert ("reconciliation_candidates", "aws-vm", ec2.discovered) in queue.calls


def test_reconciliation_requests_inspection_for_ready_resources_even_when_provider_omits_them():
    now = datetime.now(UTC)
    target_resource = (
        Resource.request(
            resource_id=uuid4(),
            project_id=uuid4(),
            environment_id=uuid4(),
            owner_id=uuid4(),
            installation_id=uuid4(),
            name=ResourceName("temporary-db"),
            specification=DatabaseSpecification(
                "postgres", "1", "local", "small", 500, 512 * 1024**2, 1024**3
            ),
            now=now - timedelta(minutes=5),
            ttl_seconds=3600,
            max_lifetime_seconds=86400,
        )
        .start_provisioning()
        .confirm_provisioning(ResourceEndpoint("127.0.0.1", 54321))
    )
    queue = Queue(None)
    queue.reconciliation_candidate_values = (
        ResourceReconciliationCandidate(
            target_resource,
            False,
            None,
            None,
            now,
        ),
    )
    provider = SourceControlProvider()
    worker = ReconcileResourceProvidersJob(
        queue, {"local": provider}, target_resource.installation_id
    )

    asyncio.run(worker.execute())

    persistence = next(call[1] for call in queue.calls if call[0] == "persist_reconciliation")
    assert persistence["resource"] == target_resource
    assert persistence["reconciliation_operation_update"].action == "reconcile"
    assert persistence["reconciliation_enqueue"]


def test_reappearing_deleted_resource_gets_a_new_generation_cleanup_operation():
    now = datetime.now(UTC)
    target_resource = Resource.request(
        resource_id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("temporary-db"),
        specification=DatabaseSpecification(
            "postgres", "1", "local", "small", 500, 512 * 1024**2, 1024**3
        ),
        now=now - timedelta(minutes=5),
        ttl_seconds=3600,
        max_lifetime_seconds=86400,
    )
    deletion_requested_at = now - timedelta(minutes=2)
    deletion = ResourceOperation.deletion_requested(
        operation_id=uuid4(),
        resource_id=target_resource.id,
        generation=2,
        now=deletion_requested_at,
    )
    deletion_claim = deletion.claim(
        token=uuid4(), now=deletion_requested_at, duration=timedelta(seconds=30)
    )
    assert deletion_claim.claim_token is not None
    old_deletion = deletion_claim.resolve_deletion(
        token=deletion_claim.claim_token,
        now=deletion_requested_at + timedelta(seconds=1),
        provider_absent=True,
        outstanding_provider_operation=False,
    ).operation
    deleting = target_resource.request_deletion()
    deleted = deleting.confirm_deletion(
        now=deletion_requested_at + timedelta(seconds=1),
        provider_absent=True,
        outstanding_provider_operations=False,
    )
    queue = Queue(None)
    queue.reconciliation_candidate_values = (
        ResourceReconciliationCandidate(deleted, True, old_deletion, None, now),
    )
    provider = SourceControlProvider()
    provider.discovered = (deleted.id,)
    worker = ReconcileResourceProvidersJob(queue, {"local": provider}, deleted.installation_id)

    asyncio.run(worker.execute())

    persistence = next(call[1] for call in queue.calls if call[0] == "persist_reconciliation")
    assert persistence["resource"].status.value == "deleting"
    assert persistence["deletion_operation_update"].resource_generation == deleted.generation + 1
    assert persistence["deletion_operation_update"].id != old_deletion.id
    assert persistence["deletion_enqueue"]


def test_expiration_decision_and_lifecycle_transition_are_orchestrated_by_handler():
    now = datetime.now(UTC)
    resource = Resource.request(
        resource_id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("temporary-db"),
        specification=DatabaseSpecification(
            "postgres", "1", "local", "small", 500, 512 * 1024**2, 1024**3
        ),
        now=now - timedelta(hours=2),
        ttl_seconds=3600,
        max_lifetime_seconds=86400,
    )
    queue = Queue(None)
    queue.expired_candidates = (ExpiredResourceCandidate(resource, None, now),)

    assert asyncio.run(ExpireResourceLeasesJob(queue).execute()) == 1
    assert [call[0] for call in queue.calls] == ["find_expired_resources", "schedule_deletion"]
    transition = queue.calls[-1][1]
    assert transition["expected_revision"] == resource.revision
    assert transition["resource"].desired_state == "deleted"
    assert transition["operation"].action == "delete"
    assert transition["enqueue"] is True


def test_stale_worker_is_cancelled_and_cleanup_is_scheduled_before_provider_effect():
    claimed = job()
    queue = Queue(claimed)
    provider = SourceControlProvider()
    now = datetime.now(UTC)
    current = asyncio.run(queue.operation_candidate(claimed))
    expired = Resource.request(
        resource_id=claimed.resource_id,
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=claimed.installation_id,
        name=ResourceName("temporary-db"),
        specification=DatabaseSpecification(
            "postgres", "1", "local", "small", 500, 512 * 1024**2, 1024**3
        ),
        now=now - timedelta(hours=2),
        ttl_seconds=3600,
        max_lifetime_seconds=86400,
    )
    queue.operation_candidate_value = ResourceOperationCandidate(
        expired, current.operation, None, now
    )

    assert not asyncio.run(make_worker(queue, provider, allow_guard())._should_execute(claimed))
    transition = queue.calls[-1][1]
    assert queue.calls[-1][0] == "persist_cancellation"
    assert transition["operation"].status == "cancelled"
    assert transition["resource"].desired_state == "deleted"
    assert transition["enqueue_at"] is not None


def test_unconfigured_target_fails_closed_without_provider_execution():
    claimed = job(target_id="unconfigured")
    queue = Queue(claimed)
    provider = SourceControlProvider()

    assert asyncio.run(make_worker(queue, provider, allow_guard()).execute())
    assert provider.calls == []
    assert queue.calls[-1][0] == "persist_failure"
    assert queue.calls[-1][1]["operation"].error_code == "target_unavailable"
    assert queue.calls[-1][1]["operation"].provider_outcome_uncertain is False
