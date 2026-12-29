import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from hub.application.resources.delete_resource import (
    DeleteResourceCommand,
    DeleteResourceHandler,
)
from hub.application.resources.renew_resource_lease import (
    RenewResourceLeaseCommand,
    RenewResourceLeaseHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.resources.resource import Resource, ResourceName, ResourceRevision
from hub.domain.resources.specification import DatabaseSpecification


def _lifecycle(now: datetime) -> Resource:
    return Resource.request(
        resource_id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("feature-db"),
        specification=DatabaseSpecification(
            "postgres", "16", "local", "small", 500, 512 * 1024**2, 1024**3
        ),
        now=now,
        ttl_seconds=1800,
        max_lifetime_seconds=7200,
    )


def test_lease_renewal_orchestrates_domain_transition_and_persistence() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    lifecycle = _lifecycle(now)
    repository = AsyncMock()
    repository.get_for_update.return_value = lifecycle
    repository.current_time.return_value = now + timedelta(minutes=5)
    repository.save_renewal.return_value = None
    command = RenewResourceLeaseCommand(
        project_id=lifecycle.project_id,
        resource_id=lifecycle.id,
        expected_revision=1,
        expires_at=now + timedelta(hours=1),
    )
    result = asyncio.run(RenewResourceLeaseHandler(repository).execute(command))

    assert result.id == lifecycle.id
    assert result.revision == 2
    assert result.expires_at == now + timedelta(hours=1)
    renewed = repository.save_renewal.await_args.args[0]
    assert renewed.revision == 2
    assert renewed.lease.expires_at == now + timedelta(hours=1)
    repository.get_for_update.assert_awaited_once_with(
        resource_id=lifecycle.id,
        project_id=lifecycle.project_id,
    )
    repository.save_renewal.assert_awaited_once_with(renewed)


def test_lease_renewal_maps_revision_conflict_without_persisting() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    lifecycle = _lifecycle(now)
    repository = AsyncMock()
    repository.get_for_update.return_value = lifecycle
    repository.current_time.return_value = now
    command = RenewResourceLeaseCommand(
        project_id=lifecycle.project_id,
        resource_id=lifecycle.id,
        expected_revision=ResourceRevision(2).value,
        expires_at=now + timedelta(hours=1),
    )

    with pytest.raises(HubApplicationError, match="Resource changed"):
        asyncio.run(RenewResourceLeaseHandler(repository).execute(command))

    repository.save_renewal.assert_not_awaited()


def test_delete_handler_applies_domain_transition_before_durable_persistence() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    lifecycle = _lifecycle(now)
    repository = AsyncMock()
    repository.get_for_update.return_value = lifecycle
    repository.current_time.return_value = now
    repository.load_deletion_operation.return_value = None
    command = DeleteResourceCommand(
        project_id=lifecycle.project_id,
        resource_id=lifecycle.id,
    )

    scheduler = AsyncMock()
    result = asyncio.run(DeleteResourceHandler(repository, scheduler).execute(command))

    assert result.resource_id == lifecycle.id
    assert not result.replayed
    deleting = repository.save_deletion.await_args.args[0]
    operation = repository.save_deletion.await_args.args[1]
    assert result.operation_id == operation.id
    assert deleting.desired_state.value == "deleted"
    assert deleting.status.value == "deleting"
    assert deleting.revision == lifecycle.revision + 1
    assert operation.action == "delete"
    assert operation.resource_generation == deleting.generation
    repository.save_deletion.assert_awaited_once_with(deleting, operation)
    scheduled_message = scheduler.schedule.await_args.args[0]
    assert UUID(scheduled_message.payload["operation_id"]) == operation.id
    assert scheduler.schedule.await_args.kwargs == {"available_at": operation.next_attempt_at}


def test_repeated_delete_does_not_persist_or_schedule_an_already_pending_operation() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    lifecycle = _lifecycle(now)
    deleting, operation, enqueue = lifecycle.request_deletion_operation(
        None,
        operation_id=uuid4(),
        now=now,
    )
    assert enqueue
    repository = AsyncMock()
    repository.get_for_update.return_value = deleting
    repository.current_time.return_value = now + timedelta(seconds=1)
    repository.load_deletion_operation.return_value = operation
    scheduler = AsyncMock()

    result = asyncio.run(
        DeleteResourceHandler(repository, scheduler).execute(
            DeleteResourceCommand(project_id=lifecycle.project_id, resource_id=lifecycle.id)
        )
    )

    assert result.operation_id == operation.id
    assert result.replayed
    repository.save_deletion.assert_not_awaited()
    scheduler.schedule.assert_not_awaited()
