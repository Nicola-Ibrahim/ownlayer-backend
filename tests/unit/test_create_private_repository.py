import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.source_control import (
    PrivateRepositoryCreationRepository,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.request_private_repository_creation import (
    GetPrivateRepositoryCreationHandler,
    GetPrivateRepositoryCreationQuery,
    RequestPrivateRepositoryCreationCommand,
    RequestPrivateRepositoryCreationHandler,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.source_control import (
    create_private_repository,
)


def _connection(*, connected: bool = True) -> SourceControlConnection:
    return SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "customer",
        uuid4(),
        connected=connected,
        installation_id=456 if connected else None,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )


def _handler(connection: SourceControlConnection, latest=None):
    connections = AsyncMock(spec=SourceControlConnectionRepository)
    connections.get_source_control_connection.return_value = connection
    creations = AsyncMock(spec=PrivateRepositoryCreationRepository)
    creations.get_latest.return_value = latest
    creations.add.return_value = True
    outbox = AsyncMock(spec=TransactionalOutbox)
    handler = RequestPrivateRepositoryCreationHandler(
        connections,
        creations,
        outbox,
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )
    return handler, connections, creations, outbox


def test_private_repository_acceptance_persists_request_and_schedules_worker():
    connection = _connection()
    handler, connections, creations, outbox = _handler(connection)
    command = RequestPrivateRepositoryCreationCommand(
        project_id=connection.project_id,
        connector_id=connection.id,
        name="api",
        description="API service",
    )

    result = asyncio.run(handler.execute(command))

    assert result.project_id == connection.project_id
    assert result.connector_id == connection.id
    assert result.name == "api"
    assert result.status is RepositoryCreationStatus.PENDING
    assert result.slug is None
    creation = creations.add.await_args.args[0]
    assert isinstance(creation, PrivateRepositoryCreation)
    assert creation.installation_id == connection.installation_id
    assert creation.account_login == connection.account_login
    assert creation.github_user_id == connection.github_user_id
    assert creation.requested_by == handler._principal.user_id
    outbox.schedule.assert_awaited_once_with(create_private_repository(creation.id))
    connections.get_source_control_connection.assert_awaited_once_with(
        project_id=connection.project_id, connector_id=connection.id, for_update=True
    )


def test_repeated_pending_creation_rearms_same_operation():
    connection = _connection()
    pending = PrivateRepositoryCreation(
        id=uuid4(),
        project_id=connection.project_id,
        connector_id=connection.id,
        requested_by=uuid4(),
        installation_id=connection.installation_id,
        account_login=connection.account_login,
        github_user_id=connection.github_user_id,
        github_user_login=connection.github_user_login,
        name="api",
        description=None,
    )
    handler, _, creations, outbox = _handler(connection, pending)

    result = asyncio.run(
        handler.execute(
            RequestPrivateRepositoryCreationCommand(
                project_id=connection.project_id, connector_id=connection.id, name="api"
            )
        )
    )

    assert result.creation_id == pending.id
    assert result.status is RepositoryCreationStatus.PENDING
    creations.add.assert_not_awaited()
    outbox.schedule.assert_awaited_once_with(create_private_repository(pending.id))


def test_private_repository_acceptance_rejects_disconnected_connector():
    connection = _connection(connected=False)
    handler, _, creations, outbox = _handler(connection)

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(
            handler.execute(
                RequestPrivateRepositoryCreationCommand(
                    project_id=connection.project_id,
                    connector_id=connection.id,
                    name="api",
                )
            )
        )

    assert failure.value.code == "connector_disconnected"
    creations.add.assert_not_awaited()
    outbox.schedule.assert_not_awaited()


def test_creation_status_query_is_project_scoped():
    connection = _connection()
    pending = PrivateRepositoryCreation(
        id=uuid4(),
        project_id=connection.project_id,
        connector_id=connection.id,
        requested_by=uuid4(),
        installation_id=connection.installation_id,
        account_login=connection.account_login,
        github_user_id=connection.github_user_id,
        github_user_login=connection.github_user_login,
        name="api",
        description=None,
    )
    creations = AsyncMock(spec=PrivateRepositoryCreationRepository)
    creations.get.return_value = pending
    handler = GetPrivateRepositoryCreationHandler(creations)

    result = asyncio.run(
        handler.execute(
            GetPrivateRepositoryCreationQuery(
                project_id=connection.project_id, creation_id=pending.id
            )
        )
    )

    assert result.creation_id == pending.id
    assert result.status is RepositoryCreationStatus.PENDING


def test_creation_status_query_exposes_persisted_failure():
    connection = _connection()
    pending = PrivateRepositoryCreation(
        id=uuid4(),
        project_id=connection.project_id,
        connector_id=connection.id,
        requested_by=uuid4(),
        installation_id=connection.installation_id,
        account_login=connection.account_login,
        github_user_id=connection.github_user_id,
        github_user_login=connection.github_user_login,
        name="api",
        description=None,
    ).fail(error_code="provider_failure")
    creations = AsyncMock(spec=PrivateRepositoryCreationRepository)
    creations.get.return_value = pending

    result = asyncio.run(
        GetPrivateRepositoryCreationHandler(creations).execute(
            GetPrivateRepositoryCreationQuery(
                project_id=connection.project_id, creation_id=pending.id
            )
        )
    )

    assert result.status is RepositoryCreationStatus.FAILED
    assert result.error_code == "provider_failure"
