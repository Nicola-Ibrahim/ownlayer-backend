"""PostgreSQL integration checks for atomic request acceptance and project scoping."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from conftest import add_test_organization
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from test_foundation_postgres import async_engine_for

from hub.application.messages.resources import ResourceOperationRequested
from hub.application.projects.create_environment import (
    CreateProjectEnvironmentCommand,
    CreateProjectEnvironmentHandler,
)
from hub.application.projects.register_project import (
    RegisterProjectCommand,
    RegisterProjectHandler,
)
from hub.application.resources.catalog import (
    PostgresOption,
    ResourceSize,
)
from hub.application.resources.request_resource import (  # noqa: E501
    RESOURCE_REQUEST_ROUTE,
    ResourceRequestInput,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import (
    DomainError,
    LeaseViolation,
    ResourceQuotaExceeded,
    ResourceQuotaUnconfigured,
    ResourceScopeMismatch,
)
from hub.domain.projects.environment import (
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import Capacity, ProjectQuotaConfiguration
from hub.domain.resources.idempotency import IdempotencyKey
from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.resource import Resource, ResourceName
from hub.domain.resources.specification import DatabaseSpecification
from hub.infra.persistence.models.project import ProjectRow
from hub.infra.persistence.models.resources import (
    IdempotencyRecord,
    Operation,
    QuotaBudget,
    Reservation,
)
from hub.infra.persistence.models.resources import (
    Resource as ResourceRow,
)
from hub.infra.persistence.models.source_control import (
    RepositoryRow,
    SourceControlConnectionRow,
    WorkflowActionRequestRow,
)
from hub.infra.persistence.outbox import SQLAlchemyTransactionalOutbox
from hub.infra.persistence.repositories.projects import (
    SQLAlchemyProjectRepository,
)
from hub.infra.persistence.repositories.resource import (
    SQLAlchemyResourceRepository,
)
from hub.infra.persistence.repositories.workflow_actions import (
    SQLAlchemyWorkflowActionRequestRepository,
)
from hub.infra.persistence.resource_reader import SQLAlchemyResourceReader
from identity.infra.persistence.models.user import UserRow
from shared.outbox.model import OutboxMessage

pytestmark = pytest.mark.postgres


def seed_identity(engine, *, user_id=None, project_id=None, project_name="demo"):
    user_id, organization_id = user_id or uuid4(), project_id or uuid4()
    with Session(engine) as session, session.begin():
        session.add(UserRow(id=user_id, username=f"user-{user_id}"))
        add_test_organization(session, user_id, organization_id)
    return user_id, organization_id


def access(user_id, project_id):
    return {"actor_id": user_id, "project_id": project_id}


def command_for(project_id, environment_id, *, display_name="test-db"):
    return ResourceRequestInput(
        environment_id, display_name, "postgres", "16", "local", "small", 3600
    )


def option(*, cpu=500, memory=512 * 1024 * 1024, storage=1024 * 1024 * 1024):
    return PostgresOption(
        requestable=True,
        unavailable_reason=None,
        size=ResourceSize("small", cpu, memory, storage),
    )


async def register(database, command):
    async with AsyncSession(database) as session, session.begin():
        return await RegisterProjectHandler(
            SQLAlchemyProjectRepository(session),
            SQLAlchemyResourceRepository(session),
            ProjectQuotaConfiguration(),
        ).execute(command)


async def request(
    database, user_id, project_id, environment_id, *, key="same-key", digest="a" * 64
):
    now = datetime.now(UTC)
    selected = option()
    request = command_for(project_id, environment_id)
    lifecycle = Resource.request(
        resource_id=uuid4(),
        project_id=project_id,
        environment_id=environment_id,
        owner_id=user_id,
        installation_id=uuid4(),
        name=ResourceName(request.display_name),
        specification=DatabaseSpecification(
            request.template_id,
            request.version,
            request.target_id,
            selected.size.id,
            selected.size.cpu_millis,
            selected.size.memory_bytes,
            selected.size.storage_bytes,
            selected.size.storage_enforcement,
        ),
        now=now,
        ttl_seconds=request.ttl_seconds,
        max_lifetime_seconds=selected.max_lifetime_seconds,
    )
    async with AsyncSession(database) as session, session.begin():
        return await accept_lifecycle(
            SQLAlchemyResourceRepository(session),
            SQLAlchemyTransactionalOutbox(session),
            user_id,
            project_id,
            lifecycle,
            IdempotencyKey(key),
            digest,
        )


def lifecycle_for(user_id, project_id, environment_id, now, ttl_seconds=3600):
    selected = option()
    request = command_for(project_id, environment_id)
    return Resource.request(
        resource_id=uuid4(),
        project_id=project_id,
        environment_id=environment_id,
        owner_id=user_id,
        installation_id=uuid4(),
        name=ResourceName(request.display_name),
        specification=DatabaseSpecification(
            request.template_id,
            request.version,
            request.target_id,
            selected.size.id,
            selected.size.cpu_millis,
            selected.size.memory_bytes,
            selected.size.storage_bytes,
            selected.size.storage_enforcement,
        ),
        now=now,
        ttl_seconds=ttl_seconds,
        max_lifetime_seconds=selected.max_lifetime_seconds,
    )


async def accept_lifecycle(repository, scheduler, user_id, project_id, lifecycle, key, digest):
    admission = await repository.lock_admission(
        project_id=project_id,
        resource=lifecycle,
    )
    replay = await repository.replay_request(
        project_id=project_id,
        actor_id=user_id,
        route=RESOURCE_REQUEST_ROUTE,
        key=key,
    )
    if replay is not None:
        if replay.request_hash != digest:
            raise HubApplicationError(
                "idempotency_conflict",
                "Idempotency key was already used for a different request",
                kind="conflict",
            )
        if replay.operation is None or replay.operation.resource_id != replay.resource_id:
            raise HubApplicationError(
                "not_found", "Resource or project not found", kind="not_found"
            )
        return replay.operation
    try:
        lifecycle = admission.require_admissible(lifecycle)
    except ResourceQuotaExceeded as error:
        raise HubApplicationError(
            "quota_exceeded", "Resource request exceeds configured capacity", kind="conflict"
        ) from error
    except ResourceQuotaUnconfigured as error:
        raise HubApplicationError(
            "quota_unconfigured", "Required resource quota is not configured", kind="unavailable"
        ) from error
    accepted_lifecycle = lifecycle.accepted_at(admission.accepted_at)
    operation = ResourceOperation.provisioning_requested(
        operation_id=uuid4(),
        resource_id=accepted_lifecycle.id,
        generation=accepted_lifecycle.generation,
        now=admission.accepted_at,
    )
    await repository.add_resource(accepted_lifecycle)
    await repository.add_operation(operation, created_at=admission.accepted_at)
    await repository.reserve_capacity(accepted_lifecycle)
    await repository.record_idempotent_request(
        actor_id=user_id,
        resource=accepted_lifecycle,
        operation_id=operation.id,
        route=RESOURCE_REQUEST_ROUTE,
        key=key,
        request_hash=digest,
    )
    await scheduler.schedule(
        ResourceOperationRequested(operation.id), available_at=admission.accepted_at
    )
    return operation


def test_registration_is_idempotent_and_creates_only_project_quota(postgres_engine):
    user_id, project_id = seed_identity(postgres_engine)
    database = async_engine_for(postgres_engine)
    registration = RegisterProjectCommand(
        organization_id=project_id,
        name="demo",
        environments=("dev", "test"),
    )
    try:
        first = asyncio.run(register(database, registration))
        second = asyncio.run(register(database, registration))
        assert first == second
        assert [environment.name for environment in first.environments] == ["dev", "test"]
        with pytest.raises(HubApplicationError) as conflict:
            asyncio.run(
                register(
                    database,
                    RegisterProjectCommand(
                        organization_id=project_id,
                        name="demo",
                        environments=("dev",),
                    ),
                )
            )
        assert conflict.value.kind == "conflict"
        with Session(postgres_engine) as session:
            budget = session.get(QuotaBudget, ("project", str(first.project_id)))
            assert (budget.max_resources, budget.max_cpu_millis) == (3, 2000)
            assert session.get(QuotaBudget, ("target", "local")) is None
    finally:
        asyncio.run(database.dispose())


def test_workflow_action_request_reservation_is_scoped_and_replayable(postgres_engine):
    user_id, organization_id = seed_identity(postgres_engine)
    project_id, connector_id, repository_id = uuid4(), uuid4(), uuid4()
    with Session(postgres_engine) as session, session.begin():
        session.add(
            ProjectRow(id=project_id, organization_id=organization_id, name="workflow-actions")
        )
        session.flush()
        session.add(
            SourceControlConnectionRow(
                id=connector_id,
                project_id=project_id,
                provider="github",
                account_login="workflow-actions",
                installation_id=456,
                account_id=789,
                connected_by=user_id,
            )
        )
        session.flush()
        session.add(
            RepositoryRow(
                id=repository_id,
                project_id=project_id,
                connector_id=connector_id,
                provider="github",
                provider_repository_id="987654",
                slug="workflow-actions/repository",
                web_url="https://github.com/workflow-actions/repository",
                default_branch="main",
            )
        )

    database = async_engine_for(postgres_engine)

    async def reserve():
        async with AsyncSession(database) as session, session.begin():
            return await SQLAlchemyWorkflowActionRequestRepository(session).reserve_workflow_action(
                project_id=project_id,
                repository_id=repository_id,
                actor_id=user_id,
                action="trigger",
                idempotency_key="same-dispatch",
                fingerprint="a" * 64,
            )

    async def scenario():
        attempts = await asyncio.gather(reserve(), reserve())
        assert sum(attempt.created for attempt in attempts) == 1
        assert all(attempt.state == "pending" for attempt in attempts)
        request_id = next(attempt.id for attempt in attempts if attempt.created)
        async with AsyncSession(database) as session, session.begin():
            assert await SQLAlchemyWorkflowActionRequestRepository(
                session
            ).complete_workflow_action(request_id=request_id, run_id="987654")
        replay = await reserve()
        assert not replay.created
        assert replay.state == "completed"
        assert replay.run_id == "987654"

        async with AsyncSession(database) as session, session.begin():
            repository = SQLAlchemyWorkflowActionRequestRepository(session)
            uncertain = await repository.reserve_workflow_action(
                project_id=project_id,
                repository_id=repository_id,
                actor_id=user_id,
                action="trigger",
                idempotency_key="ambiguous-dispatch",
                fingerprint="b" * 64,
            )
            assert uncertain.created and uncertain.state == "pending"
            assert await repository.mark_workflow_action_uncertain(request_id=uncertain.id)
        uncertain_replay = await reserve_key("ambiguous-dispatch", "b" * 64)
        assert not uncertain_replay.created
        assert uncertain_replay.state == "uncertain"
        async with AsyncSession(database) as session, session.begin():
            assert await SQLAlchemyWorkflowActionRequestRepository(
                session
            ).complete_workflow_action(request_id=uncertain_replay.id, run_id="987655")
        resolved_replay = await reserve_key("ambiguous-dispatch", "b" * 64)
        assert resolved_replay.state == "completed"
        assert resolved_replay.run_id == "987655"

        stale = await reserve_key("abandoned-dispatch", "c" * 64)
        assert stale.created and stale.state == "pending"
        async with AsyncSession(database) as session, session.begin():
            await session.execute(
                text(
                    "UPDATE workflow_action_requests "
                    "SET created_at = now() - interval '3 minutes' WHERE id = :request_id"
                ),
                {"request_id": stale.id},
            )
        recovered = await reserve_key("abandoned-dispatch", "c" * 64)
        assert not recovered.created
        assert recovered.state == "uncertain"
        async with AsyncSession(database) as session, session.begin():
            assert await SQLAlchemyWorkflowActionRequestRepository(session).reject_workflow_action(
                request_id=recovered.id,
                failure_code="workflow_not_found",
                failure_kind="not_found",
            )
        resolved_rejection = await reserve_key("abandoned-dispatch", "c" * 64)
        assert resolved_rejection.state == "rejected"
        assert resolved_rejection.failure_code == "workflow_not_found"

    async def reserve_key(key: str, fingerprint: str):
        async with AsyncSession(database) as session, session.begin():
            return await SQLAlchemyWorkflowActionRequestRepository(session).reserve_workflow_action(
                project_id=project_id,
                repository_id=repository_id,
                actor_id=user_id,
                action="trigger",
                idempotency_key=key,
                fingerprint=fingerprint,
            )

    try:
        asyncio.run(scenario())
        with Session(postgres_engine) as session:
            assert session.query(WorkflowActionRequestRow).count() == 3
    finally:
        asyncio.run(database.dispose())


def test_concurrent_project_registration_serializes_by_project_name(postgres_engine):
    _user_id, project_id = seed_identity(postgres_engine)
    database = async_engine_for(postgres_engine)
    command = RegisterProjectCommand(
        organization_id=project_id,
        name="concurrent-demo",
        environments=("dev", "preview"),
    )

    async def create_concurrently():
        return await asyncio.gather(register(database, command), register(database, command))

    try:
        first, second = asyncio.run(create_concurrently())
        assert first.project_id == second.project_id
        assert tuple(item.id for item in first.environments) == tuple(
            item.id for item in second.environments
        )
        with Session(postgres_engine) as session:
            projects = session.scalars(
                select(ProjectRow).where(ProjectRow.name == "concurrent-demo")
            ).all()
            assert len(projects) == 1
            budgets = session.scalars(
                select(QuotaBudget).where(
                    QuotaBudget.scope == "project",
                    QuotaBudget.scope_id == str(first.project_id),
                )
            ).all()
            assert len(budgets) == 1
    finally:
        asyncio.run(database.dispose())


def test_project_unique_constraint_maps_duplicate_create_and_rename(postgres_engine):
    _user_id, organization_id = seed_identity(postgres_engine)
    database = async_engine_for(postgres_engine)
    first = Project.create(
        project_id=uuid4(),
        organization_id=organization_id,
        name=ProjectName("unique-project"),
    )
    second = Project.create(
        project_id=uuid4(),
        organization_id=organization_id,
        name=ProjectName("unique-project"),
    )

    async def insert(project):
        async with AsyncSession(database) as session, session.begin():
            await SQLAlchemyProjectRepository(session).add(project)

    async def create_conflict():
        try:
            await insert(second)
        except HubApplicationError as error:
            return error
        raise AssertionError("duplicate project creation should fail")

    async def scenario():
        await insert(first)
        created_conflict = await create_conflict()
        assert created_conflict.code == "project_exists"

        other = Project.create(
            project_id=uuid4(),
            organization_id=organization_id,
            name=ProjectName("rename-source"),
        )
        await insert(other)
        try:
            async with AsyncSession(database) as session, session.begin():
                repository = SQLAlchemyProjectRepository(session)
                loaded = await repository.get_for_update(other.id)
                assert loaded is not None
                await repository.save(loaded.rename(ProjectName("unique-project")))
        except HubApplicationError as error:
            assert error.code == "project_name_conflict"
        else:
            raise AssertionError("duplicate project rename should fail")

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(database.dispose())


def test_concurrent_project_creation_relies_on_unique_constraint(postgres_engine):
    _user_id, organization_id = seed_identity(postgres_engine)
    database = async_engine_for(postgres_engine)

    async def insert(project_id):
        project = Project.create(
            project_id=project_id,
            organization_id=organization_id,
            name=ProjectName("simultaneous-project"),
        )
        try:
            async with AsyncSession(database) as session, session.begin():
                await SQLAlchemyProjectRepository(session).add(project)
            return "created"
        except HubApplicationError as error:
            return error.code

    async def scenario():
        outcomes = await asyncio.gather(insert(uuid4()), insert(uuid4()))
        assert outcomes.count("created") == 1
        assert outcomes.count("project_exists") == 1

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(database.dispose())


def test_concurrent_project_aggregate_changes_preserve_both_environments(postgres_engine):
    _user_id, organization_id = seed_identity(postgres_engine)
    project = Project.create(
        project_id=uuid4(),
        organization_id=organization_id,
        name=ProjectName("aggregate-concurrency"),
    )
    database = async_engine_for(postgres_engine)

    async def create_environment(name):
        async with AsyncSession(database) as session, session.begin():
            return await CreateProjectEnvironmentHandler(
                SQLAlchemyProjectRepository(session)
            ).execute(CreateProjectEnvironmentCommand(project_id=project.id, name=name))

    async def scenario():
        async with AsyncSession(database) as session, session.begin():
            await SQLAlchemyProjectRepository(session).add(project)
        results = await asyncio.gather(
            create_environment("development"), create_environment("production")
        )
        assert {result.name for result in results} == {"development", "production"}
        async with AsyncSession(database) as session:
            loaded = await SQLAlchemyProjectRepository(session).get(project.id)
            assert loaded is not None
            assert {environment.name.value for environment in loaded.environments} == {
                "development",
                "production",
            }

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(database.dispose())


def test_project_update_preserves_environment_ids_and_does_not_upsert(postgres_engine):
    project_id = uuid4()
    database = async_engine_for(postgres_engine)

    async def update_project() -> None:
        try:
            async with AsyncSession(database) as session, session.begin():
                from hub.infra.persistence.models.organizations import OrganizationRow

                organization_id = uuid4()
                session.add(OrganizationRow(id=organization_id, name="update-test"))
                await session.flush()
                repository = SQLAlchemyProjectRepository(session)
                original = Project.register(
                    project_id=project_id,
                    organization_id=organization_id,
                    name=ProjectName("before"),
                    environment_names=(EnvironmentName("dev"), EnvironmentName("prod")),
                    environment_ids=(uuid4(), uuid4()),
                )
                await repository.add(original)
            async with AsyncSession(database) as session, session.begin():
                repository = SQLAlchemyProjectRepository(session)
                loaded = await repository.get(project_id)
                assert loaded is not None
                assert {item.maximum_lifetime_seconds for item in loaded.environments} == {86_400}
                assert not await repository.save(replace(loaded, organization_id=uuid4()))
                assert await repository.get(project_id) == loaded
                assert await repository.save(loaded.rename(ProjectName("after")))
                updated = await repository.get(project_id)
                assert updated is not None
                assert updated.name.value == "after"
                assert updated.environments == loaded.environments
                policy_updated = updated.set_environment_maximum_lifetime(
                    environment_id=updated.environments[0].id,
                    maximum_lifetime_seconds=3600,
                )
                assert await repository.save(policy_updated)
                policy_loaded = await repository.get(project_id)
                assert policy_loaded is not None
                assert (
                    next(
                        item.maximum_lifetime_seconds
                        for item in policy_loaded.environments
                        if item.id == updated.environments[0].id
                    )
                    == 3600
                )
                persistent_environment_id = updated.environments[1].id
                persistent_policy = policy_loaded.set_environment_lifetime(
                    environment_id=persistent_environment_id,
                    lifetime=EnvironmentLifetime.PERSISTENT,
                    maximum_lifetime_seconds=None,
                )
                assert await repository.save(persistent_policy)
                persistent_loaded = await repository.get(project_id)
                assert persistent_loaded is not None
                persistent_environment = next(
                    item
                    for item in persistent_loaded.environments
                    if item.id == persistent_environment_id
                )
                assert persistent_environment.lifetime is EnvironmentLifetime.PERSISTENT
                assert persistent_environment.maximum_lifetime_seconds is None
                with pytest.raises(DomainError, match="do not expire automatically"):
                    persistent_environment.maximum_expiry(datetime.now(UTC))
                with pytest.raises(DomainError, match="Unassign the customer server"):
                    persistent_environment.assign_customer_server(
                        server_id=uuid4(),
                        domain=EnvironmentDomain("app.example.com"),
                    ).set_lifetime(EnvironmentLifetime.EPHEMERAL)
                missing = Project.register(
                    project_id=uuid4(),
                    organization_id=organization_id,
                    name=ProjectName("missing"),
                    environment_names=(EnvironmentName("dev"),),
                    environment_ids=(uuid4(),),
                )
                assert not await repository.save(missing)
        finally:
            await database.dispose()

    asyncio.run(update_project())


def test_resource_admission_applies_project_environment_lifetime(postgres_engine):
    user_id, project_id = seed_identity(postgres_engine, project_name="lifetime-policy")
    database = async_engine_for(postgres_engine)
    registration = asyncio.run(
        register(
            database,
            RegisterProjectCommand(
                organization_id=project_id,
                name="lifetime-policy",
                environments=("dev",),
            ),
        )
    )
    project_id = registration.project_id
    environment_id = registration.environments[0].id
    now = datetime.now(UTC)

    async def verify_policy_cap() -> None:
        try:
            async with AsyncSession(database) as session, session.begin():
                projects = SQLAlchemyProjectRepository(session)
                project = await projects.get(project_id)
                assert project is not None
                policy = project.set_environment_maximum_lifetime(
                    environment_id=environment_id,
                    maximum_lifetime_seconds=1800,
                )
                assert await projects.save(policy)

                repository = SQLAlchemyResourceRepository(session)
                await repository.initialize_target_quota(
                    "local", Capacity(10, 10000, 10_000_000_000, 10_000_000_000)
                )
                selected = option()
                request = command_for(project_id, environment_id)
                resource = Resource.request(
                    resource_id=uuid4(),
                    project_id=project_id,
                    environment_id=environment_id,
                    owner_id=user_id,
                    installation_id=uuid4(),
                    name=ResourceName(request.display_name),
                    specification=DatabaseSpecification(
                        request.template_id,
                        request.version,
                        request.target_id,
                        selected.size.id,
                        selected.size.cpu_millis,
                        selected.size.memory_bytes,
                        selected.size.storage_bytes,
                        selected.size.storage_enforcement,
                    ),
                    now=now,
                    ttl_seconds=900,
                    max_lifetime_seconds=selected.max_lifetime_seconds,
                )
                admission = await repository.lock_admission(
                    project_id=project_id,
                    resource=resource,
                )
                admitted = admission.require_admissible(resource)
                assert admitted.lease.max_lifetime_seconds == 1800

                too_long = Resource.request(
                    resource_id=uuid4(),
                    project_id=project_id,
                    environment_id=environment_id,
                    owner_id=user_id,
                    installation_id=uuid4(),
                    name=ResourceName("too-long-db"),
                    specification=resource.specification,
                    now=now,
                    ttl_seconds=1801,
                    max_lifetime_seconds=selected.max_lifetime_seconds,
                )
                with pytest.raises(LeaseViolation):
                    admission.require_admissible(too_long)
        finally:
            await database.dispose()

    asyncio.run(verify_policy_cap())


def test_duplicate_requests_replay_and_concurrent_duplicates_allocate_once(postgres_engine):
    user_id, project_id = seed_identity(postgres_engine)
    with Session(postgres_engine) as session, session.begin():
        session.add(
            QuotaBudget(
                scope="target",
                scope_id="local",
                max_resources=10,
                max_cpu_millis=10000,
                max_memory_bytes=2**40,
                max_storage_bytes=2**40,
            )
        )
    database = async_engine_for(postgres_engine)
    try:
        registration = asyncio.run(
            register(
                database,
                RegisterProjectCommand(
                    organization_id=project_id,
                    name="demo",
                    environments=("dev",),
                ),
            )
        )
        project_id = registration.project_id
        environment_id = registration.environments[0].id

        async def concurrent():
            return await asyncio.gather(
                request(database, user_id, project_id, environment_id),
                request(database, user_id, project_id, environment_id),
            )

        first, second = asyncio.run(concurrent())
        assert first == second
        with Session(postgres_engine) as session:
            assert session.scalar(select(func.count()).select_from(ResourceRow)) == 1
            assert session.scalar(select(func.count()).select_from(Operation)) == 1
            assert session.scalar(select(func.count()).select_from(Reservation)) == 1
            assert session.scalar(select(func.count()).select_from(IdempotencyRecord)) == 1
            outbox_message = session.scalar(select(OutboxMessage))
            assert outbox_message is not None
            assert outbox_message.topic == "devops_platform.resources.process_operation"
            assert outbox_message.payload == {"operation_id": str(first.id)}
        with pytest.raises(HubApplicationError) as conflict:
            asyncio.run(request(database, user_id, project_id, environment_id, digest="b" * 64))
        assert conflict.value.code == "idempotency_conflict"

        async def replay_after_acceptance():
            async with AsyncSession(database) as session:
                repository = SQLAlchemyResourceRepository(session)
                return await repository.replay_request(
                    project_id=project_id,
                    actor_id=user_id,
                    route=RESOURCE_REQUEST_ROUTE,
                    key=IdempotencyKey("same-key"),
                )

        replay = asyncio.run(replay_after_acceptance())
        assert replay is not None
        assert replay.request_hash == "a" * 64
        assert replay.operation == first
    finally:
        asyncio.run(database.dispose())


def test_quota_boundary_counts_unreleased_reservations_and_scopes_reads(postgres_engine):
    user_id, project_id = seed_identity(postgres_engine)
    _other_user, other_project_id = seed_identity(postgres_engine, project_name="other")
    with Session(postgres_engine) as session, session.begin():
        session.add(
            QuotaBudget(
                scope="target",
                scope_id="local",
                max_resources=1,
                max_cpu_millis=10000,
                max_memory_bytes=2**40,
                max_storage_bytes=2**40,
            )
        )
    database = async_engine_for(postgres_engine)
    try:
        registrations = [
            asyncio.run(
                register(
                    database,
                    RegisterProjectCommand(
                        organization_id=project,
                        name=name,
                        environments=("dev",),
                    ),
                )
            )
            for name, project in (
                ("demo", project_id),
                ("other", other_project_id),
            )
        ]
        project_ids = [registration.project_id for registration in registrations]
        with Session(postgres_engine) as session, session.begin():
            for project_id in project_ids:
                budget = session.get(QuotaBudget, ("project", str(project_id)))
                assert budget is not None
                budget.max_resources = 1
                budget.max_cpu_millis = 500
                budget.max_memory_bytes = 512 * 1024 * 1024
                budget.max_storage_bytes = 2**30
        accepted = asyncio.run(
            request(database, user_id, project_ids[0], registrations[0].environments[0].id)
        )
        with pytest.raises(HubApplicationError) as over:
            asyncio.run(
                request(
                    database,
                    user_id,
                    project_ids[0],
                    registrations[0].environments[0].id,
                    key="second",
                )
            )
        assert over.value.code == "quota_exceeded"
        with pytest.raises(HubApplicationError) as target_over:
            asyncio.run(
                request(
                    database,
                    user_id,
                    project_ids[1],
                    registrations[1].environments[0].id,
                    key="other-project",
                )
            )
        assert target_over.value.code == "quota_exceeded"

        async def assert_project_scoping():
            async with AsyncSession(database) as session:
                reader = SQLAlchemyResourceReader(session)
                resource = await reader.find_resource(
                    accepted.resource_id, project_id=project_ids[0]
                )
                operation = await reader.find_operation(accepted.id, project_id=project_ids[0])
                assert resource is not None and resource.project_id == project_ids[0]
                assert operation is not None and operation.resource_id == accepted.resource_id
                assert resource.current_operation is not None
                assert resource.current_operation.id == accepted.id
                assert resource.current_operation.status == accepted.status
                empty_resources = await reader.list_resources(project_ids[1], None, 20)
                assert empty_resources.items == ()

        asyncio.run(assert_project_scoping())
    finally:
        asyncio.run(database.dispose())


def test_concurrent_distinct_keys_respect_project_quota(postgres_engine):
    user_id, project_id = seed_identity(postgres_engine)
    with Session(postgres_engine) as session, session.begin():
        session.add(
            QuotaBudget(
                scope="target",
                scope_id="local",
                max_resources=10,
                max_cpu_millis=10000,
                max_memory_bytes=2**40,
                max_storage_bytes=2**40,
            )
        )
    database = async_engine_for(postgres_engine)
    try:
        registration = asyncio.run(
            register(
                database,
                RegisterProjectCommand(
                    organization_id=project_id,
                    name="demo",
                    environments=("dev",),
                ),
            )
        )
        project_id = registration.project_id
        with Session(postgres_engine) as session, session.begin():
            budget = session.get(QuotaBudget, ("project", str(project_id)))
            budget.max_resources = 1

        async def concurrent():
            return await asyncio.gather(
                request(
                    database,
                    user_id,
                    project_id,
                    registration.environments[0].id,
                    key="project-capacity-a",
                    digest="a" * 64,
                ),
                request(
                    database,
                    user_id,
                    project_id,
                    registration.environments[0].id,
                    key="project-capacity-b",
                    digest="b" * 64,
                ),
                return_exceptions=True,
            )

        outcomes = asyncio.run(concurrent())
        accepted = [result for result in outcomes if not isinstance(result, Exception)]
        rejected = [result for result in outcomes if isinstance(result, HubApplicationError)]
        assert len(accepted) == len(rejected) == 1
        assert rejected[0].code == "quota_exceeded"
        with Session(postgres_engine) as session:
            for model in (ResourceRow, Operation, Reservation):
                assert session.scalar(select(func.count()).select_from(model)) == 1
    finally:
        asyncio.run(database.dispose())


def test_concurrent_projects_respect_shared_target_quota(postgres_engine):
    first_user, first_project = seed_identity(postgres_engine)
    second_user, second_project = seed_identity(postgres_engine, project_name="other")
    with Session(postgres_engine) as session, session.begin():
        session.add(
            QuotaBudget(
                scope="target",
                scope_id="local",
                max_resources=1,
                max_cpu_millis=10000,
                max_memory_bytes=2**40,
                max_storage_bytes=2**40,
            )
        )
    database = async_engine_for(postgres_engine)
    try:
        registrations = [
            asyncio.run(
                register(
                    database,
                    RegisterProjectCommand(
                        organization_id=project,
                        name=name,
                        environments=("dev",),
                    ),
                )
            )
            for name, project in (
                ("demo", first_project),
                ("other", second_project),
            )
        ]
        project_ids = [registration.project_id for registration in registrations]

        async def concurrent():
            return await asyncio.gather(
                request(
                    database,
                    first_user,
                    project_ids[0],
                    registrations[0].environments[0].id,
                    key="target-capacity-a",
                    digest="a" * 64,
                ),
                request(
                    database,
                    second_user,
                    project_ids[1],
                    registrations[1].environments[0].id,
                    key="target-capacity-b",
                    digest="b" * 64,
                ),
                return_exceptions=True,
            )

        outcomes = asyncio.run(concurrent())
        accepted = [result for result in outcomes if not isinstance(result, Exception)]
        rejected = [result for result in outcomes if isinstance(result, HubApplicationError)]
        assert len(accepted) == len(rejected) == 1
        assert rejected[0].code == "quota_exceeded"
        with Session(postgres_engine) as session:
            for model in (ResourceRow, Operation, Reservation):
                assert session.scalar(select(func.count()).select_from(model)) == 1
    finally:
        asyncio.run(database.dispose())


def test_lease_starts_after_quota_lock_wait(postgres_engine):
    user_id, project_id = seed_identity(postgres_engine)
    with Session(postgres_engine) as session, session.begin():
        session.add(
            QuotaBudget(
                scope="target",
                scope_id="local",
                max_resources=10,
                max_cpu_millis=10000,
                max_memory_bytes=2**40,
                max_storage_bytes=2**40,
            )
        )
    database = async_engine_for(postgres_engine)
    try:
        registration = asyncio.run(
            register(
                database,
                RegisterProjectCommand(
                    organization_id=project_id,
                    name="demo",
                    environments=("dev",),
                ),
            )
        )
        project_id = registration.project_id
        environment_id = registration.environments[0].id
        app_name = "ledger-lease-lock-test"

        async def submit_after_lock_wait():
            async with AsyncSession(database) as lock_holder:
                async with lock_holder.begin():
                    accepted_at = await lock_holder.scalar(select(func.clock_timestamp()))
                    assert accepted_at is not None
                    accepted_at = accepted_at.astimezone(UTC)
                    old_expiry = accepted_at + timedelta(seconds=1)
                    for scope, scope_id in sorted(
                        (("project", str(project_id)), ("target", "local"))
                    ):
                        await lock_holder.scalar(
                            select(QuotaBudget)
                            .where(
                                QuotaBudget.scope == scope,
                                QuotaBudget.scope_id == scope_id,
                            )
                            .with_for_update()
                        )

                    async def accept_blocked_request():
                        async with (
                            AsyncSession(database) as request_session,
                            request_session.begin(),
                        ):
                            await request_session.execute(
                                text(f"SET application_name = '{app_name}'")
                            )
                            return await accept_lifecycle(
                                SQLAlchemyResourceRepository(request_session),
                                SQLAlchemyTransactionalOutbox(request_session),
                                user_id,
                                project_id,
                                lifecycle_for(user_id, project_id, environment_id, accepted_at, 1),
                                IdempotencyKey("lease-after-lock"),
                                "e" * 64,
                            )

                    request_task = asyncio.create_task(accept_blocked_request())
                    try:
                        async with asyncio.timeout(5):
                            while True:
                                if request_task.done():
                                    await request_task
                                await lock_holder.execute(text("SELECT pg_stat_clear_snapshot()"))
                                waiting = await lock_holder.scalar(
                                    text(
                                        "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                                        "WHERE application_name = :app_name "
                                        "AND wait_event_type = 'Lock')"
                                    ),
                                    {"app_name": app_name},
                                )
                                if waiting:
                                    break
                                await asyncio.sleep(0.01)
                            while (
                                await lock_holder.scalar(select(func.clock_timestamp()))
                                < old_expiry
                            ):
                                await asyncio.sleep(0.01)
                    except BaseException:
                        request_task.cancel()
                        await asyncio.gather(request_task, return_exceptions=True)
                        raise
                return await request_task, old_expiry

        accepted, previous_expiry = asyncio.run(submit_after_lock_wait())
        with Session(postgres_engine) as session:
            resource = session.get(ResourceRow, accepted.resource_id)
            assert resource.created_at >= previous_expiry
            assert resource.expires_at - resource.created_at == timedelta(seconds=1)
    finally:
        asyncio.run(database.dispose())


def test_acceptance_rolls_back_all_ledger_rows_with_outer_transaction(postgres_engine):
    user_id, project_id = seed_identity(postgres_engine)
    with Session(postgres_engine) as session, session.begin():
        session.add(
            QuotaBudget(
                scope="target",
                scope_id="local",
                max_resources=10,
                max_cpu_millis=10000,
                max_memory_bytes=2**40,
                max_storage_bytes=2**40,
            )
        )
    database = async_engine_for(postgres_engine)
    try:
        registration = asyncio.run(
            register(
                database,
                RegisterProjectCommand(
                    organization_id=project_id,
                    name="demo",
                    environments=("dev",),
                ),
            )
        )
        project_id = registration.project_id

        async def rolled_back():
            async with AsyncSession(database) as session:
                async with session.begin():
                    await accept_lifecycle(
                        SQLAlchemyResourceRepository(session),
                        SQLAlchemyTransactionalOutbox(session),
                        user_id,
                        project_id,
                        lifecycle_for(
                            user_id,
                            project_id,
                            registration.environments[0].id,
                            datetime.now(UTC),
                        ),
                        IdempotencyKey("rolled-back"),
                        "c" * 64,
                    )
                    raise RuntimeError("force caller rollback")

        with pytest.raises(RuntimeError):
            asyncio.run(rolled_back())
        with Session(postgres_engine) as session:
            for model in (
                ResourceRow,
                Operation,
                Reservation,
                IdempotencyRecord,
                OutboxMessage,
            ):
                assert session.scalar(select(func.count()).select_from(model)) == 0
    finally:
        asyncio.run(database.dispose())


def test_request_requires_registered_environment_and_target_quota(postgres_engine):
    user_id, project_id = seed_identity(postgres_engine)
    database = async_engine_for(postgres_engine)
    try:
        registration = asyncio.run(
            register(
                database,
                RegisterProjectCommand(
                    organization_id=project_id,
                    name="demo",
                    environments=("dev",),
                ),
            )
        )
        project_id = registration.project_id
        now = datetime.now(UTC)
        with pytest.raises(HubApplicationError) as missing_target:
            asyncio.run(request(database, user_id, project_id, registration.environments[0].id))
        assert missing_target.value.code == "quota_unconfigured"
        with Session(postgres_engine) as session, session.begin():
            session.add(
                QuotaBudget(
                    scope="target",
                    scope_id="local",
                    max_resources=10,
                    max_cpu_millis=10000,
                    max_memory_bytes=2**40,
                    max_storage_bytes=2**40,
                )
            )
        with pytest.raises(ResourceScopeMismatch):

            async def invalid_environment():
                async with AsyncSession(database) as session, session.begin():
                    await accept_lifecycle(
                        SQLAlchemyResourceRepository(session),
                        SQLAlchemyTransactionalOutbox(session),
                        user_id,
                        project_id,
                        lifecycle_for(user_id, project_id, uuid4(), now),
                        IdempotencyKey("invalid-env"),
                        "d" * 64,
                    )

            asyncio.run(invalid_environment())
    finally:
        asyncio.run(database.dispose())


def test_target_quota_initialization_preserves_operator_capacity(postgres_engine):
    database = async_engine_for(postgres_engine)
    operator_capacity = Capacity(2, 1500, 3 * 2**30, 8 * 2**30)
    configured_capacity = Capacity(10, 10000, 10 * 2**30, 100 * 2**30)

    async def initialize(capacity):
        async with AsyncSession(database) as session, session.begin():
            await SQLAlchemyResourceRepository(session).initialize_target_quota("local", capacity)

    try:
        asyncio.run(initialize(operator_capacity))
        asyncio.run(initialize(configured_capacity))
        with Session(postgres_engine) as session:
            budget = session.get(QuotaBudget, ("target", "local"))
            assert budget is not None
            assert (
                budget.max_resources,
                budget.max_cpu_millis,
                budget.max_memory_bytes,
                budget.max_storage_bytes,
            ) == (
                operator_capacity.resources,
                operator_capacity.cpu_millis,
                operator_capacity.memory_bytes,
                operator_capacity.storage_bytes,
            )
    finally:
        asyncio.run(database.dispose())
