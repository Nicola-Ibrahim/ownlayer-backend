import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.source.get_source_preparation import (
    GetSourcePreparationHandler,
    GetSourcePreparationQuery,
)
from hub.application.source_control.source.request_source_preparation import (
    RequestSourcePreparationCommand,
    RequestSourcePreparationHandler,
)
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.domain.source_control.source_preparation import SourcePreparation, SourcePreparationStatus

NOW = datetime.now(UTC)


def _repository(*, connected: bool = True) -> ConnectedRepository:
    return ConnectedRepository(
        id=uuid4(),
        project_id=uuid4(),
        connection_id=uuid4(),
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="repo-123",
        slug=RepositorySlug("example/api"),
        web_url="https://github.com/example/api",
        default_branch="main",
        connected=connected,
    )


def test_request_source_preparation_persists_aggregate_and_schedules_same_generation():
    repository = _repository()
    integrations = AsyncMock()
    integrations.get_repository_state.return_value = repository
    preparations = AsyncMock()
    preparations.get_active.return_value = None
    preparations.current_time.return_value = NOW
    preparations.add.return_value = True
    scheduler = AsyncMock()
    handler = RequestSourcePreparationHandler(preparations, integrations, scheduler)
    command = RequestSourcePreparationCommand(
        project_id=repository.project_id,
        repository_id=repository.id,
        ref="main",
    )

    result = asyncio.run(handler.execute(command))

    saved = preparations.add.await_args.args[0]
    assert result.preparation_id == saved.id
    assert result.status is SourcePreparationStatus.PENDING
    assert result.requested_ref == "main"
    scheduled_message = scheduler.schedule.await_args.args[0]
    assert UUID(scheduled_message.payload["preparation_id"]) == saved.id
    assert scheduled_message.payload["generation"] == saved.generation
    assert scheduler.schedule.await_args.kwargs == {"available_at": saved.next_attempt_at}


def test_request_source_preparation_is_idempotent_for_an_active_matching_ref():
    repository = _repository()
    active = SourcePreparation.request(
        preparation_id=uuid4(),
        project_id=repository.project_id,
        repository_id=repository.id,
        requested_ref="main",
        now=NOW,
    )
    integrations = AsyncMock()
    integrations.get_repository_state.return_value = repository
    preparations = AsyncMock()
    preparations.get_active.return_value = active
    scheduler = AsyncMock()
    handler = RequestSourcePreparationHandler(preparations, integrations, scheduler)

    result = asyncio.run(
        handler.execute(
            RequestSourcePreparationCommand(
                project_id=repository.project_id,
                repository_id=repository.id,
                ref="main",
            )
        )
    )

    assert result.preparation_id == active.id
    preparations.add.assert_not_awaited()
    scheduler.schedule.assert_not_awaited()


def test_request_source_preparation_rejects_disconnected_repository():
    repository = _repository(connected=False)
    integrations = AsyncMock()
    integrations.get_repository_state.return_value = repository
    handler = RequestSourcePreparationHandler(AsyncMock(), integrations, AsyncMock())

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            handler.execute(
                RequestSourcePreparationCommand(
                    project_id=repository.project_id,
                    repository_id=repository.id,
                    ref="main",
                )
            )
        )

    assert error.value.code == "repository_not_found"


def test_get_source_preparation_is_scoped_to_the_requested_project():
    project_id = uuid4()
    preparations = AsyncMock()
    preparations.get.return_value = None
    handler = GetSourcePreparationHandler(preparations)
    query = GetSourcePreparationQuery(project_id=project_id, preparation_id=uuid4())

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.execute(query))

    assert error.value.code == "source_preparation_not_found"
    preparations.get.assert_awaited_once_with(
        project_id=project_id, preparation_id=query.preparation_id
    )


@pytest.mark.parametrize("ref", ["", " main", "main ", "main\nother"])
def test_source_preparation_command_rejects_invalid_ref(ref: str):
    with pytest.raises(ValidationError):
        RequestSourcePreparationCommand(project_id=uuid4(), repository_id=uuid4(), ref=ref)
