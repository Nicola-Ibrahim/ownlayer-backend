"""PostgreSQL persistence checks for durable resource-worker recovery semantics."""

import asyncio
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from conftest import add_test_organization
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from test_foundation_postgres import async_engine_for

from hub.application.interfaces.provisioning import DatabaseCredentials, ProviderFailure
from hub.application.resources.delete_resource import DeleteResourceCommand, DeleteResourceHandler
from hub.domain.resources.operation import OperationRetryPolicy
from hub.domain.resources.resource import ResourceEndpoint
from hub.infra.persistence.environments.models import (
    EnvironmentInstanceResourceRow,
    EnvironmentInstanceRow,
)
from hub.infra.persistence.outbox import SQLAlchemyTransactionalOutbox
from hub.infra.persistence.projects.models import ProjectEnvironmentRow, ProjectRow
from hub.infra.persistence.resources.models import (
    ProviderOrphanRow,
    QuotaBudgetRow,
    ReservationRow,
    ResourceOperationRow,
    ResourceRow,
    ResourceSecretRow,
)
from hub.infra.persistence.resources.repository import (
    SQLAlchemyResourceRepository,
)
from hub.infra.security.credentials import FernetResourceCredentialCipher
from hub.messages.infrastructure import RESOURCE_OPERATION_TOPIC
from identity.infra.persistence.models.user import UserRow
from shared.outbox.model import OutboxMessage
from worker.jobs.resources.contracts import DeletionObservation, ResourceProviderEndpoint
from worker.jobs.resources.execute_operation import ExecuteResourceOperationJob
from worker.jobs.resources.expiration import ExpireResourceLeasesJob
from worker.persistence.effect_guards import PostgresResourceEffectGuard
from worker.persistence.resource_operations import SQLAlchemyResourceExecutionRepository
from worker.providers.security import SecureDatabaseCredentialGenerator

pytestmark = pytest.mark.postgres

KEY = "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="


def claim(queue, operation_id=None):
    @asynccontextmanager
    async def unused_guard(_resource_id):
        yield True

    worker = ExecuteResourceOperationJob(
        queue,
        {},
        unused_guard,
        OperationRetryPolicy(),
        SecureDatabaseCredentialGenerator(),
    )
    return asyncio.run(worker._claim_operation(operation_id))


def request_deletion(database, resource_id):
    async def execute():
        async with AsyncSession(database) as session, session.begin():
            project_id = await session.scalar(
                select(ResourceRow.project_id).where(ResourceRow.id == resource_id)
            )
            assert project_id is not None
            handler = DeleteResourceHandler(
                SQLAlchemyResourceRepository(session),
                SQLAlchemyTransactionalOutbox(session),
            )
            return await handler.execute(
                DeleteResourceCommand(project_id=project_id, resource_id=resource_id)
            )

    async def verify_outbox(result):
        async with AsyncSession(database) as session:
            messages = await session.scalars(
                select(OutboxMessage).where(OutboxMessage.topic == RESOURCE_OPERATION_TOPIC)
            )
            assert any(
                message.payload.get("operation_id") == str(result.operation_id)
                for message in messages
            )

    result = asyncio.run(execute())
    asyncio.run(verify_outbox(result))
    return result


def test_effect_guard_fences_concurrent_work_without_occupying_the_pool(postgres_engine):
    async def exercise():
        engine = create_async_engine(
            postgres_engine.url, pool_size=1, max_overflow=0, pool_timeout=1
        )
        guard = PostgresResourceEffectGuard(engine)
        resource_id = uuid4()
        try:
            async with guard(resource_id) as acquired:
                assert acquired
                assert engine.pool.checkedout() == 0
                async with guard(resource_id) as competing:
                    assert not competing
                async with engine.connect() as connection:
                    assert await connection.scalar(select(1)) == 1
            async with guard(resource_id) as reacquired:
                assert reacquired
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def seed_resource(
    engine,
    *,
    status="pending",
    expires_in=3600,
    action="provision",
    deadline_expired=False,
    environment_instance=False,
):
    user_id, project_id = uuid4(), uuid4()
    organization_id = uuid4()
    installation_id, resource_id, environment_id = uuid4(), uuid4(), uuid4()
    operation_id, now = uuid4(), datetime.now(UTC)
    created_at = now + timedelta(seconds=expires_in - 10) if expires_in <= 0 else now
    with Session(engine) as session, session.begin():
        session.add(UserRow(id=user_id, username=f"worker-user-{user_id}"))
        add_test_organization(session, user_id, organization_id)
        session.add_all(
            [
                ProjectRow(
                    id=project_id,
                    organization_id=organization_id,
                    name=f"worker-project-{project_id}",
                ),
            ]
        )
        session.flush()
        session.add(
            ProjectEnvironmentRow(
                id=environment_id,
                organization_id=organization_id,
                project_id=project_id,
                name="test",
            )
        )
        session.flush()
        resource = ResourceRow(
            id=resource_id,
            environment_id=environment_id,
            owner_id=user_id,
            project_id=project_id,
            display_name="worker-test-db",
            template_id="postgres",
            target_id="local",
            size_id="small",
            configuration={
                "version": "16",
                "cpu_millis": 500,
                "memory_bytes": 536870912,
                "max_lifetime_seconds": 7200,
            },
            work_reference=None,
            desired_state="running",
            status=status,
            revision=1,
            generation=1,
            installation_id=installation_id,
            provider_id=None,
            endpoint=({"host": "127.0.0.1", "port": 54321} if status == "ready" else None),
            failure_code=("provider_failure" if status in {"failed", "cleanup_failed"} else None),
            deletion_reason=None,
            created_at=created_at,
            expires_at=now + timedelta(seconds=expires_in),
            deleted_at=None,
        )
        session.add(resource)
        session.flush()
        if environment_instance:
            instance_id = uuid4()
            session.add(
                EnvironmentInstanceRow(
                    id=instance_id,
                    project_id=project_id,
                    definition_id=environment_id,
                    owner_id=user_id,
                    source_repository_id=None,
                    source_commit_sha=None,
                    build_id=None,
                    build_ready=False,
                    pull_request_number=None,
                    status="requested",
                    generation=1,
                    version=0,
                    created_at=now,
                    expires_at=now + timedelta(hours=2),
                    completed_at=None,
                    cleanup_requested_at=None,
                    failure_code=None,
                )
            )
            session.flush()
            session.add(
                EnvironmentInstanceResourceRow(
                    project_id=project_id,
                    environment_id=instance_id,
                    resource_id=resource_id,
                    ready=False,
                    cleanup_pending=False,
                )
            )
        session.add(
            ResourceOperationRow(
                id=operation_id,
                resource_id=resource_id,
                resource_generation=1,
                action=action,
                status="pending",
                attempts=0,
                next_attempt_at=now,
                deadline_at=now - timedelta(seconds=1)
                if deadline_expired
                else now + timedelta(hours=1),
                claim_token=None,
                claim_expires_at=None,
                heartbeat_at=None,
                provider_outcome_uncertain=False,
                error_code=None,
                created_at=now,
                completed_at=None,
            )
        )
        session.add(
            ReservationRow(
                resource_id=resource_id,
                cpu_millis=500,
                memory_bytes=536870912,
                storage_bytes=1073741824,
                released_at=None,
            )
        )
        session.add(
            QuotaBudgetRow(
                scope="project",
                scope_id=str(project_id),
                max_resources=3,
                max_cpu_millis=2000,
                max_memory_bytes=2147483648,
                max_storage_bytes=4294967296,
            )
        )
    return installation_id, resource_id, operation_id, created_at


def queue_for(engine, installation_id):
    database = async_engine_for(engine)
    queue = SQLAlchemyResourceExecutionRepository(
        async_sessionmaker(database, expire_on_commit=False),
        installation_id,
        FernetResourceCredentialCipher(KEY, "test-key"),
        "test-key",
    )
    return database, queue


def test_expired_worker_claim_is_recovered_with_same_encrypted_credentials(postgres_engine):
    installation_id, _, operation_id, _ = seed_resource(postgres_engine)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        first = claim(queue)
        assert first is not None
        with Session(postgres_engine) as session, session.begin():
            operation = session.get(ResourceOperationRow, operation_id)
            now = datetime.now(UTC)
            operation.next_attempt_at = now - timedelta(seconds=3)
            operation.heartbeat_at = now - timedelta(seconds=2)
            operation.claim_expires_at = now - timedelta(seconds=1)
        second = claim(queue)
        assert second is not None
        assert second.claim_token != first.claim_token
        assert second.credentials == first.credentials
        with Session(postgres_engine) as session:
            stored = session.get(ResourceSecretRow, first.resource_id)
            assert stored is not None
            assert first.credentials.password.encode() not in stored.ciphertext
    finally:
        asyncio.run(database.dispose())


def test_heartbeat_persists_domain_transition_and_rejects_replay(postgres_engine):
    installation_id, _, operation_id, _ = seed_resource(postgres_engine)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        job = claim(queue)
        assert job is not None
        candidate = asyncio.run(queue.operation_candidate(job))
        assert candidate is not None
        renewed = candidate.operation.heartbeat(
            token=job.claim_token,
            now=candidate.observed_at,
            duration=timedelta(seconds=30),
        )

        assert asyncio.run(
            queue.persist_heartbeat(claim=job, expected=candidate, operation=renewed)
        )
        assert not asyncio.run(
            queue.persist_heartbeat(claim=job, expected=candidate, operation=renewed)
        )
        with Session(postgres_engine) as session:
            operation = session.get(ResourceOperationRow, operation_id)
            assert operation.heartbeat_at == candidate.observed_at
            assert operation.claim_expires_at == candidate.observed_at + timedelta(seconds=30)
    finally:
        asyncio.run(database.dispose())


def test_expired_pending_provision_is_failed_and_scheduled_for_cleanup(postgres_engine):
    installation_id, resource_id, operation_id, _ = seed_resource(
        postgres_engine, deadline_expired=True
    )
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        cleanup_job = claim(queue)
        assert cleanup_job is not None and cleanup_job.action == "delete"
        with Session(postgres_engine) as session:
            resource = session.get(ResourceRow, resource_id)
            operation = session.get(ResourceOperationRow, operation_id)
            cleanup = session.scalar(
                select(ResourceOperationRow).where(
                    ResourceOperationRow.resource_id == resource_id,
                    ResourceOperationRow.action == "delete",
                )
            )
            assert operation.status == "failed"
            assert operation.error_code == "deadline_exceeded"
            assert resource.status == "deleting"
            assert resource.desired_state == "deleted"
            assert cleanup is not None and cleanup.status == "running"
    finally:
        asyncio.run(database.dispose())


def test_stale_failure_cannot_overwrite_new_generation_or_clear_uncertainty(postgres_engine):
    installation_id, resource_id, _, _ = seed_resource(postgres_engine)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        job = claim(queue)
        assert job is not None
        with Session(postgres_engine) as session, session.begin():
            resource = session.get(ResourceRow, resource_id)
            resource.generation = 2
            resource.revision = 2
            resource.status = "deleting"
            resource.desired_state = "deleted"
            resource.deletion_reason = "requested"
            before = (resource.status, resource.failure_code, resource.desired_state)
        worker = ExecuteResourceOperationJob(
            queue,
            {},
            PostgresResourceEffectGuard(database),
            OperationRetryPolicy(),
            SecureDatabaseCredentialGenerator(),
        )
        asyncio.run(worker._record_failure(job, ProviderFailure("late_failure", uncertain=False)))
        with Session(postgres_engine) as session:
            resource = session.get(ResourceRow, resource_id)
            operation = session.get(ResourceOperationRow, job.operation_id)
            assert (resource.status, resource.failure_code, resource.desired_state) == before
            assert operation.status == "cancelled"
            assert operation.provider_outcome_uncertain is True
    finally:
        asyncio.run(database.dispose())


def test_retry_schedule_and_outbox_wakeup_commit_together(postgres_engine):
    installation_id, _, operation_id, _ = seed_resource(postgres_engine)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        job = claim(queue, operation_id)
        assert job is not None
        worker = ExecuteResourceOperationJob(
            queue,
            {},
            PostgresResourceEffectGuard(database),
            OperationRetryPolicy(),
            SecureDatabaseCredentialGenerator(),
        )
        asyncio.run(
            worker._record_failure(job, ProviderFailure("temporary_failure", uncertain=False))
        )
        with Session(postgres_engine) as session:
            operation = session.get(ResourceOperationRow, operation_id)
            message = session.scalar(select(OutboxMessage))
            assert operation is not None and operation.status == "pending"
            assert message is not None
            assert message.topic == RESOURCE_OPERATION_TOPIC
            assert message.payload == {"operation_id": str(operation_id)}
            assert message.available_at == operation.next_attempt_at
    finally:
        asyncio.run(database.dispose())


def test_ready_transition_persists_the_domain_endpoint(postgres_engine):
    installation_id, resource_id, _, _ = seed_resource(postgres_engine, environment_instance=True)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        job = claim(queue)
        assert job is not None
        worker = ExecuteResourceOperationJob(
            queue,
            {},
            PostgresResourceEffectGuard(database),
            OperationRetryPolicy(),
            SecureDatabaseCredentialGenerator(),
        )
        asyncio.run(worker._record_ready(job, ResourceProviderEndpoint("db.internal", 54321)))
        with Session(postgres_engine) as session:
            resource = session.get(ResourceRow, resource_id)
            assert resource.status == "ready"
            assert resource.endpoint == {"host": "db.internal", "port": 54321}
            environment = session.scalar(select(EnvironmentInstanceRow))
            association = session.scalar(select(EnvironmentInstanceResourceRow))
            assert environment is not None and environment.status == "ready"
            assert environment.version == 1
            assert association is not None and association.ready
    finally:
        asyncio.run(database.dispose())


def test_stale_environment_fact_does_not_commit_partial_resource_readiness(postgres_engine):
    installation_id, resource_id, _, _ = seed_resource(postgres_engine, environment_instance=True)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        job = claim(queue)
        assert job is not None

        async def reject_stale_environment() -> bool:
            candidate = await queue.operation_candidate(job)
            assert candidate is not None
            endpoint = ResourceEndpoint("db.internal", 54321)
            ready_resource = candidate.resource.confirm_provisioning(endpoint)
            completed_operation = candidate.operation.complete(
                token=job.claim_token,
                now=candidate.observed_at,
            )
            expected_environments = await queue.environment_readiness_candidates(candidate.resource)
            updated_environments = tuple(
                environment.confirm_resource_ready(
                    generation=environment.generation,
                    resource_id=resource_id,
                    project_id=candidate.resource.project_id,
                    environment_id=environment.id,
                    now=candidate.observed_at,
                )
                for environment in expected_environments
            )
            async with AsyncSession(database) as session, session.begin():
                environment_row = await session.scalar(select(EnvironmentInstanceRow))
                assert environment_row is not None
                environment_row.version += 1
            return await queue.persist_ready(
                claim=job,
                expected=candidate,
                operation=completed_operation,
                resource=ready_resource,
                expected_environments=expected_environments,
                environments=updated_environments,
                preview_handoffs=(),
            )

        assert not asyncio.run(reject_stale_environment())
        with Session(postgres_engine) as session:
            resource = session.get(ResourceRow, resource_id)
            operation = session.scalar(
                select(ResourceOperationRow).where(ResourceOperationRow.resource_id == resource_id)
            )
            assert resource is not None and resource.status == "provisioning"
            assert operation is not None and operation.status == "running"
    finally:
        asyncio.run(database.dispose())


def test_late_provision_completion_cannot_override_delete_intent(postgres_engine):
    installation_id, resource_id, _, _ = seed_resource(postgres_engine)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        job = claim(queue)
        assert job is not None

        request_deletion(database, resource_id)
        worker = ExecuteResourceOperationJob(
            queue,
            {},
            PostgresResourceEffectGuard(database),
            OperationRetryPolicy(),
            SecureDatabaseCredentialGenerator(),
        )
        asyncio.run(worker._record_ready(job, ResourceProviderEndpoint("127.0.0.1", 54321)))
        with Session(postgres_engine) as session:
            resource = session.get(ResourceRow, resource_id)
            provision = session.get(ResourceOperationRow, job.operation_id)
            deletion = session.scalar(
                select(ResourceOperationRow).where(
                    ResourceOperationRow.resource_id == resource_id,
                    ResourceOperationRow.action == "delete",
                )
            )
            assert resource.status == "deleting"
            assert resource.desired_state == "deleted"
            assert resource.endpoint is None
            assert provision.status == "cancelled"
            assert deletion is not None and deletion.status == "pending"
    finally:
        asyncio.run(database.dispose())


def test_concurrent_deletion_requests_reuse_the_generation_fenced_operation(postgres_engine):
    _installation_id, resource_id, _, _ = seed_resource(postgres_engine, status="provisioning")
    database = async_engine_for(postgres_engine)
    try:

        async def delete_once():
            async with AsyncSession(database) as session, session.begin():
                project_id = await session.scalar(
                    select(ResourceRow.project_id).where(ResourceRow.id == resource_id)
                )
                assert project_id is not None
                return await DeleteResourceHandler(
                    SQLAlchemyResourceRepository(session),
                    SQLAlchemyTransactionalOutbox(session),
                ).execute(DeleteResourceCommand(project_id=project_id, resource_id=resource_id))

        async def concurrent():
            return await asyncio.gather(delete_once(), delete_once())

        first, second = asyncio.run(concurrent())
        assert first.operation_id == second.operation_id
        assert sorted((first.replayed, second.replayed)) == [False, True]
        with Session(postgres_engine) as session:
            deletion_operations = session.scalars(
                select(ResourceOperationRow).where(
                    ResourceOperationRow.resource_id == resource_id,
                    ResourceOperationRow.action == "delete",
                )
            ).all()
            assert len(deletion_operations) == 1
            outbox_rows = session.scalars(
                select(OutboxMessage).where(OutboxMessage.topic == RESOURCE_OPERATION_TOPIC)
            ).all()
            assert (
                sum(
                    row.payload.get("operation_id") == str(first.operation_id)
                    for row in outbox_rows
                )
                == 1
            )
    finally:
        asyncio.run(database.dispose())


def test_resource_discovery_prefers_the_terminal_reconciliation_for_current_generation(
    postgres_engine,
):
    _installation_id, resource_id, _, created_at = seed_resource(postgres_engine, status="ready")
    reconcile_id = uuid4()
    with Session(postgres_engine) as session, session.begin():
        provision = session.scalar(
            select(ResourceOperationRow).where(
                ResourceOperationRow.resource_id == resource_id,
                ResourceOperationRow.action == "provision",
            )
        )
        assert provision is not None
        provision.status = "succeeded"
        provision.completed_at = created_at
        session.add(
            ResourceOperationRow(
                id=reconcile_id,
                resource_id=resource_id,
                resource_generation=1,
                action="reconcile",
                status="succeeded",
                attempts=1,
                next_attempt_at=created_at,
                deadline_at=created_at + timedelta(hours=1),
                claim_token=None,
                claim_expires_at=None,
                heartbeat_at=None,
                provider_outcome_uncertain=False,
                error_code=None,
                created_at=created_at + timedelta(seconds=1),
                completed_at=created_at + timedelta(seconds=2),
            )
        )

    async def find_resource():
        database = async_engine_for(postgres_engine)
        try:
            async with AsyncSession(database) as session:
                project_id = await session.scalar(
                    select(ResourceRow.project_id).where(ResourceRow.id == resource_id)
                )
                assert project_id is not None
                return await SQLAlchemyResourceRepository(session).find_resource(
                    resource_id, project_id=project_id
                )
        finally:
            await database.dispose()

    discovered = asyncio.run(find_resource())
    assert discovered is not None
    assert discovered.current_operation is not None
    assert discovered.current_operation.id == reconcile_id


def test_renewal_changes_lease_revision_but_does_not_fence_provision_generation(
    postgres_engine,
):
    installation_id, resource_id, _, created_at = seed_resource(postgres_engine)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        job = claim(queue)
        assert job is not None
        with Session(postgres_engine) as session, session.begin():
            resource = session.get(ResourceRow, resource_id)
            resource.expires_at = created_at + timedelta(hours=2)
            resource.revision += 1
        worker = ExecuteResourceOperationJob(
            queue,
            {},
            PostgresResourceEffectGuard(database),
            OperationRetryPolicy(),
            SecureDatabaseCredentialGenerator(),
        )
        assert asyncio.run(worker._should_execute(job)) is True
    finally:
        asyncio.run(database.dispose())


def test_expiry_after_claim_is_cancelled_by_worker_application_before_provider_effect(
    postgres_engine,
):
    installation_id, resource_id, _, created_at = seed_resource(postgres_engine)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        job = claim(queue)
        assert job is not None
        with Session(postgres_engine) as session, session.begin():
            resource = session.get(ResourceRow, resource_id)
            resource.expires_at = created_at + timedelta(seconds=1)
            resource.revision += 1
        time.sleep(1.05)
        worker = ExecuteResourceOperationJob(
            queue,
            {},
            PostgresResourceEffectGuard(database),
            OperationRetryPolicy(),
            SecureDatabaseCredentialGenerator(),
        )

        assert not asyncio.run(worker._should_execute(job))
        with Session(postgres_engine) as session:
            resource = session.get(ResourceRow, resource_id)
            provision = session.get(ResourceOperationRow, job.operation_id)
            deletion = session.scalar(
                select(ResourceOperationRow).where(
                    ResourceOperationRow.resource_id == resource_id,
                    ResourceOperationRow.action == "delete",
                )
            )
            assert resource.desired_state == "deleted"
            assert resource.status == "deleting"
            assert provision.status == "cancelled"
            assert deletion is not None and deletion.status == "pending"
    finally:
        asyncio.run(database.dispose())


def test_delete_releases_reservation_only_after_confirmed_absence_and_unknown_resolution(
    postgres_engine,
):
    installation_id, resource_id, _, _ = seed_resource(postgres_engine, status="ready")
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        with Session(postgres_engine) as session, session.begin():
            provision = session.scalar(
                select(ResourceOperationRow).where(
                    ResourceOperationRow.resource_id == resource_id,
                    ResourceOperationRow.action == "provision",
                )
            )
            provision.status = "succeeded"
            provision.provider_outcome_uncertain = False

        # Create the generation-fenced intent through the application command and outbox.
        request_deletion(database, resource_id)
        delete_job = claim(queue)
        assert delete_job is not None and delete_job.action == "delete"
        with Session(postgres_engine) as session, session.begin():
            provision = session.scalar(
                select(ResourceOperationRow).where(
                    ResourceOperationRow.resource_id == resource_id,
                    ResourceOperationRow.action == "provision",
                )
            )
            provision.status = "pending"
            provision.claim_token = None
            provision.claim_expires_at = None
            provision.heartbeat_at = None
            provision.error_code = None
            provision.completed_at = None
            provision.provider_outcome_uncertain = True
            session.add(
                ResourceSecretRow(
                    resource_id=resource_id,
                    key_id="test-key",
                    ciphertext=FernetResourceCredentialCipher(KEY, "test-key").encrypt(
                        resource_id,
                        DatabaseCredentials("user", "database", "password", "admin"),
                    ),
                )
            )
        worker = ExecuteResourceOperationJob(
            queue,
            {},
            PostgresResourceEffectGuard(database),
            OperationRetryPolicy(),
            SecureDatabaseCredentialGenerator(),
        )
        asyncio.run(
            worker._record_deleted(
                delete_job,
                DeletionObservation(absent=True, observed_owned_object=False),
            )
        )
        with Session(postgres_engine) as session:
            assert session.get(ResourceRow, resource_id).status == "cleanup_failed"
            assert session.get(ReservationRow, resource_id).released_at is None

        # Owned-object observation resolves the uncertain provision attempt, but absence
        # must still be confirmed before quota and encrypted credentials are released.
        with Session(postgres_engine) as session, session.begin():
            delete_op = session.get(ResourceOperationRow, delete_job.operation_id)
            delete_op.status = "pending"
            delete_op.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        retry = claim(queue)
        assert retry is not None and retry.action == "delete"
        asyncio.run(
            worker._record_deleted(
                retry,
                DeletionObservation(absent=True, observed_owned_object=True),
            )
        )
        with Session(postgres_engine) as session:
            assert session.get(ResourceRow, resource_id).status == "deleted"
            assert session.get(ReservationRow, resource_id).released_at is not None
            assert session.get(ResourceSecretRow, resource_id) is None
    finally:
        asyncio.run(database.dispose())


def test_delete_atomically_cancels_unstarted_provision_when_provider_confirms_absence(
    postgres_engine,
):
    installation_id, resource_id, _, _ = seed_resource(postgres_engine)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        request_deletion(database, resource_id)
        delete_job = claim(queue)
        assert delete_job is not None and delete_job.action == "delete"
        worker = ExecuteResourceOperationJob(
            queue,
            {},
            PostgresResourceEffectGuard(database),
            OperationRetryPolicy(),
            SecureDatabaseCredentialGenerator(),
        )

        asyncio.run(
            worker._record_deleted(
                delete_job,
                DeletionObservation(absent=True, observed_owned_object=False),
            )
        )

        with Session(postgres_engine) as session:
            resource = session.get(ResourceRow, resource_id)
            provision = session.scalar(
                select(ResourceOperationRow).where(
                    ResourceOperationRow.resource_id == resource_id,
                    ResourceOperationRow.action == "provision",
                )
            )
            deletion = session.scalar(
                select(ResourceOperationRow).where(
                    ResourceOperationRow.resource_id == resource_id,
                    ResourceOperationRow.action == "delete",
                )
            )
            reservation = session.get(ReservationRow, resource_id)
            assert resource.status == "deleted"
            assert provision.status == "cancelled"
            assert not provision.provider_outcome_uncertain
            assert deletion.status == "succeeded"
            assert reservation.released_at is not None
            assert not session.scalars(
                select(ResourceOperationRow).where(
                    ResourceOperationRow.resource_id == resource_id,
                    ResourceOperationRow.status.in_(("pending", "running")),
                )
            ).all()
    finally:
        asyncio.run(database.dispose())


def test_expiry_sweep_tracks_expired_resources_and_orphans_without_false_orphan(
    postgres_engine,
):
    installation_id, resource_id, _, _ = seed_resource(postgres_engine, expires_in=-5)
    database, queue = queue_for(postgres_engine, installation_id)
    orphan_id = uuid4()
    try:
        asyncio.run(ExpireResourceLeasesJob(queue).execute())
        asyncio.run(queue.record_provider_orphans((resource_id, orphan_id)))
        with Session(postgres_engine) as session:
            resource = session.get(ResourceRow, resource_id)
            assert resource.desired_state == "deleted"
            assert resource.status == "deleting"
            orphan = session.get(ProviderOrphanRow, orphan_id)
            assert orphan is not None and orphan.installation_id == installation_id
            assert orphan_id != resource.id
    finally:
        asyncio.run(database.dispose())


def test_reconcile_does_not_call_a_skip_locked_ledger_resource_an_orphan(postgres_engine):
    installation_id, resource_id, _, _ = seed_resource(postgres_engine)
    database, queue = queue_for(postgres_engine, installation_id)
    try:
        with Session(postgres_engine) as locker, locker.begin():
            resource = locker.scalar(
                select(ResourceRow).where(ResourceRow.id == resource_id).with_for_update()
            )
            assert resource is not None
            candidates = asyncio.run(
                queue.reconciliation_candidates(target_id="local", resource_ids=(resource_id,))
            )
            assert len(candidates) == 1
            accepted = asyncio.run(
                queue.persist_reconciliation(
                    expected=candidates[0],
                    resource=candidates[0].resource,
                    deletion_operation_update=None,
                    deletion_enqueue=False,
                    reconciliation_operation_update=None,
                    reconciliation_enqueue=False,
                )
            )
            assert not accepted
            with Session(postgres_engine) as check:
                assert check.get(ProviderOrphanRow, resource_id) is None
    finally:
        asyncio.run(database.dispose())


def test_reconciliation_candidates_are_scoped_to_the_requested_provider_target(postgres_engine):
    installation_id, local_resource_id, _, _ = seed_resource(postgres_engine)
    _, vm_resource_id, _, _ = seed_resource(postgres_engine)
    with Session(postgres_engine) as session, session.begin():
        vm_resource = session.get(ResourceRow, vm_resource_id)
        assert vm_resource is not None
        vm_resource.installation_id = installation_id
        vm_resource.target_id = "aws-vm"

    database, queue = queue_for(postgres_engine, installation_id)
    try:
        local = asyncio.run(queue.reconciliation_candidates(target_id="local", resource_ids=()))
        virtual_machine = asyncio.run(
            queue.reconciliation_candidates(target_id="aws-vm", resource_ids=())
        )

        assert tuple(item.resource.id for item in local) == (local_resource_id,)
        assert tuple(item.resource.id for item in virtual_machine) == (vm_resource_id,)
    finally:
        asyncio.run(database.dispose())
