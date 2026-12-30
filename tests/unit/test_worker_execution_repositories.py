import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from ownlayer_contracts.delivery import (
    preview_deploy,
)
from worker.persistence import resource_operations as resource_repository
from worker.persistence import source_preparation as source_preparation_repository


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


class _Session:
    def __init__(self, query_results):
        self.query_results = iter(query_results)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def begin(self):
        return _Transaction()

    async def scalars(self, _statement):
        return next(self.query_results)


def test_expired_resource_scan_excludes_persistent_environment_resources(monkeypatch):
    statements = []

    class CapturingSession(_Session):
        async def scalars(self, query):
            statements.append(query)
            return []

    session = CapturingSession(([],))
    repository = resource_repository.SQLAlchemyResourceExecutionRepository(
        sessions=lambda: session,
        installation_id=uuid4(),
        cipher=None,
        key_id="test",
    )
    monkeypatch.setattr(
        resource_repository, "database_now", AsyncMock(return_value=datetime.now(UTC))
    )

    asyncio.run(repository.find_expired_resources())

    assert len(statements) == 2
    compiled = str(
        statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "project_environments.lifetime = 'ephemeral'" in compiled


def test_provider_orphans_are_upserted_in_one_scoped_statement(monkeypatch):
    known_id, orphan_id = uuid4(), uuid4()
    session = _Session(())
    session.scalars = AsyncMock(return_value=(known_id,))
    session.execute = AsyncMock()
    repository = resource_repository.SQLAlchemyResourceExecutionRepository(
        sessions=lambda: session,
        installation_id=uuid4(),
        cipher=None,
        key_id="test",
    )
    monkeypatch.setattr(
        resource_repository, "database_now", AsyncMock(return_value=datetime.now(UTC))
    )

    asyncio.run(repository.record_provider_orphans((known_id, orphan_id, orphan_id)))

    session.execute.assert_awaited_once()
    statement = session.execute.await_args.args[0]
    compiled = str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "ON CONFLICT (resource_id) DO UPDATE" in compiled
    assert str(orphan_id) in compiled
    assert str(known_id) not in compiled


def test_source_preparation_recovery_only_rearms_active_deadline_expirations(monkeypatch):
    session = _Session(())
    session.execute = AsyncMock(return_value=[])
    repository = source_preparation_repository.SQLAlchemySourcePreparationExecutionRepository(
        sessions=lambda: session
    )
    now = datetime.now(UTC)
    monkeypatch.setattr(source_preparation_repository, "database_now", AsyncMock(return_value=now))

    asyncio.run(repository.recoverable())

    statement = session.execute.await_args.args[0]
    compiled = str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert (
        "source_preparations.status IN ('pending', 'running') AND "
        "source_preparations.deadline_at <= "
    ) in compiled


def test_stale_environment_candidate_is_rejected_before_any_persistence_mutation(monkeypatch):
    project_id, resource_id, environment_id = uuid4(), uuid4(), uuid4()
    definition_id = uuid4()
    expected_environment = SimpleNamespace(id=environment_id, version=1)
    current_environment = SimpleNamespace(id=environment_id, version=2)
    expected_operation = SimpleNamespace()
    expected_resource = SimpleNamespace(id=resource_id, project_id=project_id, revision=4)
    expected = SimpleNamespace(
        resource=expected_resource,
        operation=expected_operation,
        environments=(expected_environment,),
    )
    resource_row = SimpleNamespace(revision=4, environment_id=definition_id)
    operation_row = SimpleNamespace()
    environment_row = SimpleNamespace(
        id=environment_id, project_id=project_id, definition_id=definition_id
    )
    session = _Session(([environment_row], [], []))
    repository = resource_repository.SQLAlchemyResourceExecutionRepository(
        sessions=lambda: session,
        installation_id=uuid4(),
        cipher=None,
        key_id="test",
    )
    monkeypatch.setattr(
        repository,
        "_locked",
        AsyncMock(return_value=(resource_row, operation_row)),
    )
    monkeypatch.setattr(
        resource_repository, "database_now", AsyncMock(return_value=datetime.now(UTC))
    )
    monkeypatch.setattr(
        resource_repository,
        "resource_operation_from_row",
        Mock(return_value=expected_operation),
    )
    monkeypatch.setattr(
        resource_repository,
        "reconstruct_environment_instances",
        AsyncMock(return_value=(current_environment,)),
    )
    apply_resource_state = Mock()
    apply_resource_operation = Mock()
    apply_environment_state = Mock()
    enqueue_preview = AsyncMock()
    monkeypatch.setattr(resource_repository, "apply_resource_state", apply_resource_state)
    monkeypatch.setattr(resource_repository, "apply_resource_operation", apply_resource_operation)
    monkeypatch.setattr(
        resource_repository, "apply_environment_instance_state", apply_environment_state
    )
    monkeypatch.setattr(resource_repository, "enqueue_outbox_message", enqueue_preview)

    accepted = asyncio.run(
        repository.persist_ready(
            claim=SimpleNamespace(),
            expected=expected,
            operation=SimpleNamespace(),
            resource=SimpleNamespace(id=resource_id, project_id=project_id),
            expected_environments=(expected_environment,),
            environments=(),
            preview_handoffs=(),
        )
    )

    assert accepted is False
    apply_resource_state.assert_not_called()
    apply_resource_operation.assert_not_called()
    apply_environment_state.assert_not_called()
    enqueue_preview.assert_not_awaited()


def test_ready_preview_environment_is_enqueued_from_domain_state(monkeypatch):
    project_id, resource_id, environment_id, build_id = (uuid4() for _ in range(4))
    definition_id = uuid4()
    expected_environment = SimpleNamespace(
        id=environment_id,
        project_id=project_id,
        definition_id=definition_id,
        version=3,
        generation=2,
    )
    ready_environment = SimpleNamespace(
        id=environment_id,
        project_id=project_id,
        version=4,
        generation=2,
        build_id=build_id,
        preview_deployment_is_ready=True,
        ready_resource_ids=frozenset({resource_id}),
    )
    association = SimpleNamespace(
        project_id=project_id,
        environment_id=environment_id,
        resource_id=resource_id,
        ready=False,
    )
    resource_row = SimpleNamespace(revision=4, environment_id=definition_id)
    environment_row = SimpleNamespace(
        id=environment_id,
        project_id=project_id,
        definition_id=definition_id,
    )
    session = _Session(([environment_row], [association], []))
    expected_operation = object()
    repository = resource_repository.SQLAlchemyResourceExecutionRepository(
        sessions=lambda: session,
        installation_id=uuid4(),
        cipher=None,
        key_id="test",
    )
    now = datetime.now(UTC)
    monkeypatch.setattr(
        repository, "_locked", AsyncMock(return_value=(resource_row, expected_operation))
    )
    monkeypatch.setattr(resource_repository, "database_now", AsyncMock(return_value=now))
    monkeypatch.setattr(
        resource_repository,
        "resource_operation_from_row",
        Mock(return_value=expected_operation),
    )
    monkeypatch.setattr(
        resource_repository,
        "reconstruct_environment_instances",
        AsyncMock(return_value=(expected_environment,)),
    )
    monkeypatch.setattr(resource_repository, "apply_resource_state", Mock())
    monkeypatch.setattr(resource_repository, "apply_resource_operation", Mock())
    monkeypatch.setattr(resource_repository, "apply_environment_instance_state", Mock())
    enqueue_preview = AsyncMock()
    monkeypatch.setattr(resource_repository, "enqueue_outbox_message", enqueue_preview)

    accepted = asyncio.run(
        repository.persist_ready(
            claim=SimpleNamespace(),
            expected=SimpleNamespace(
                resource=SimpleNamespace(id=resource_id, project_id=project_id, revision=4),
                operation=expected_operation,
                environments=(expected_environment,),
            ),
            operation=expected_operation,
            resource=SimpleNamespace(id=resource_id, project_id=project_id),
            expected_environments=(expected_environment,),
            environments=(ready_environment,),
            preview_handoffs=((environment_id, build_id),),
        )
    )

    assert accepted is True
    message = preview_deploy(project_id, environment_id, build_id)
    enqueue_preview.assert_awaited_once_with(
        session,
        message.topic,
        message.payload,
        message_id=message.message_id,
        available_at=now,
    )


def test_invalid_environment_version_is_rejected_before_persistence_mutation(monkeypatch):
    project_id, resource_id, environment_id = uuid4(), uuid4(), uuid4()
    definition_id = uuid4()
    environment = SimpleNamespace(
        id=environment_id,
        project_id=project_id,
        definition_id=definition_id,
        version=3,
        generation=2,
    )
    association = SimpleNamespace(
        project_id=project_id,
        environment_id=environment_id,
        resource_id=resource_id,
        ready=False,
    )
    resource_row = SimpleNamespace(revision=4, environment_id=definition_id)
    operation_row = SimpleNamespace()
    environment_row = SimpleNamespace(
        id=environment_id, project_id=project_id, definition_id=definition_id
    )
    session = _Session(([environment_row], [association], []))
    repository = resource_repository.SQLAlchemyResourceExecutionRepository(
        sessions=lambda: session,
        installation_id=uuid4(),
        cipher=None,
        key_id="test",
    )
    monkeypatch.setattr(
        repository,
        "_locked",
        AsyncMock(return_value=(resource_row, operation_row)),
    )
    monkeypatch.setattr(
        resource_repository, "database_now", AsyncMock(return_value=datetime.now(UTC))
    )
    monkeypatch.setattr(
        resource_repository,
        "resource_operation_from_row",
        Mock(return_value=SimpleNamespace()),
    )
    monkeypatch.setattr(
        resource_repository,
        "reconstruct_environment_instances",
        AsyncMock(return_value=(environment,)),
    )
    apply_resource_state = Mock()
    apply_resource_operation = Mock()
    apply_environment_state = Mock()
    enqueue_preview = AsyncMock()
    monkeypatch.setattr(resource_repository, "apply_resource_state", apply_resource_state)
    monkeypatch.setattr(resource_repository, "apply_resource_operation", apply_resource_operation)
    monkeypatch.setattr(
        resource_repository, "apply_environment_instance_state", apply_environment_state
    )
    monkeypatch.setattr(resource_repository, "enqueue_outbox_message", enqueue_preview)

    accepted = asyncio.run(
        repository.persist_ready(
            claim=SimpleNamespace(),
            expected=SimpleNamespace(
                resource=SimpleNamespace(id=resource_id, project_id=project_id, revision=4),
                operation=SimpleNamespace(),
                environments=(environment,),
            ),
            operation=SimpleNamespace(),
            resource=SimpleNamespace(id=resource_id, project_id=project_id),
            expected_environments=(environment,),
            environments=(
                SimpleNamespace(
                    id=environment_id,
                    project_id=project_id,
                    version=3,
                    generation=2,
                    resource_ids=(resource_id,),
                    ready_resource_ids=frozenset({resource_id}),
                ),
            ),
            preview_handoffs=(),
        )
    )

    assert accepted is False
    apply_resource_state.assert_not_called()
    apply_resource_operation.assert_not_called()
    apply_environment_state.assert_not_called()
    enqueue_preview.assert_not_awaited()


def test_resource_readiness_rejects_environment_from_another_definition(monkeypatch):
    project_id, resource_id, environment_id = uuid4(), uuid4(), uuid4()
    resource_definition_id, instance_definition_id = uuid4(), uuid4()
    expected_environment = SimpleNamespace(
        id=environment_id,
        project_id=project_id,
        definition_id=instance_definition_id,
        version=1,
        generation=1,
    )
    expected_operation = SimpleNamespace()
    expected_resource = SimpleNamespace(id=resource_id, project_id=project_id, revision=4)
    expected = SimpleNamespace(
        resource=expected_resource,
        operation=expected_operation,
        environments=(expected_environment,),
    )
    resource_row = SimpleNamespace(revision=4, environment_id=resource_definition_id)
    operation_row = SimpleNamespace()
    environment_row = SimpleNamespace(
        id=environment_id,
        project_id=project_id,
        definition_id=instance_definition_id,
    )
    session = _Session(([environment_row], [], []))
    repository = resource_repository.SQLAlchemyResourceExecutionRepository(
        sessions=lambda: session,
        installation_id=uuid4(),
        cipher=None,
        key_id="test",
    )
    monkeypatch.setattr(
        repository,
        "_locked",
        AsyncMock(return_value=(resource_row, operation_row)),
    )
    monkeypatch.setattr(
        resource_repository, "database_now", AsyncMock(return_value=datetime.now(UTC))
    )
    monkeypatch.setattr(
        resource_repository,
        "resource_operation_from_row",
        Mock(return_value=expected_operation),
    )
    monkeypatch.setattr(
        resource_repository,
        "reconstruct_environment_instances",
        AsyncMock(return_value=(expected_environment,)),
    )
    apply_resource_state = Mock()
    apply_resource_operation = Mock()
    apply_environment_state = Mock()
    enqueue_preview = AsyncMock()
    monkeypatch.setattr(resource_repository, "apply_resource_state", apply_resource_state)
    monkeypatch.setattr(resource_repository, "apply_resource_operation", apply_resource_operation)
    monkeypatch.setattr(
        resource_repository, "apply_environment_instance_state", apply_environment_state
    )
    monkeypatch.setattr(resource_repository, "enqueue_outbox_message", enqueue_preview)

    accepted = asyncio.run(
        repository.persist_ready(
            claim=SimpleNamespace(),
            expected=expected,
            operation=SimpleNamespace(),
            resource=SimpleNamespace(id=resource_id, project_id=project_id),
            expected_environments=(expected_environment,),
            environments=(),
            preview_handoffs=(),
        )
    )

    assert accepted is False
    apply_resource_state.assert_not_called()
    apply_resource_operation.assert_not_called()
    apply_environment_state.assert_not_called()
    enqueue_preview.assert_not_awaited()
