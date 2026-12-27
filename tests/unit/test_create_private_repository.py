import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hub.application.interfaces.source_control import (
    GitHubConnectionAccess,
    GitHubInstallation,
    GitHubRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.create_private_repository import (
    CreatePrivateRepositoryCommand,
    CreatePrivateRepositoryHandler,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from identity.contracts import AuthenticatedPrincipal


def _connection() -> SourceControlConnection:
    return SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "customer",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )


def test_create_private_repository_calls_provider_then_associates_local_repository():
    connection = _connection()
    access = AsyncMock()
    access.get_github_connection_access.return_value = GitHubConnectionAccess(
        connection=connection,
        installation=GitHubInstallation(installation_id=456),
        authorizing_user_id=987654,
        authorizing_user_login="octocat",
    )
    access.associate_repository.side_effect = lambda candidate, **_kwargs: candidate
    provider = AsyncMock()
    provider.create_private_repository.return_value = GitHubRepository(
        provider_repository_id="1234",
        slug="customer/api",
        web_url="https://github.com/customer/api",
        default_branch="main",
        private=True,
    )
    authorization = AsyncMock()
    authorization.has_repository_write_access.return_value = True
    principal = AuthenticatedPrincipal(uuid4(), uuid4())
    handler = CreatePrivateRepositoryHandler(access, provider, authorization, principal)
    command = CreatePrivateRepositoryCommand(
        project_id=connection.project_id,
        connector_id=connection.id,
        name="api",
        description="API service",
    )

    result = asyncio.run(handler.execute(command))

    provider.create_private_repository.assert_awaited_once_with(
        GitHubInstallation(installation_id=456), "customer", "api", "API service"
    )
    access.associate_repository.assert_awaited_once()
    assert result.project_id == connection.project_id
    assert result.connector_id == connection.id
    assert result.slug == "customer/api"


def test_create_private_repository_rejects_another_accounts_repository():
    connection = _connection()
    access = AsyncMock()
    access.get_github_connection_access.return_value = GitHubConnectionAccess(
        connection=connection,
        installation=GitHubInstallation(installation_id=456),
        authorizing_user_id=987654,
        authorizing_user_login="octocat",
    )
    provider = AsyncMock()
    provider.create_private_repository.return_value = GitHubRepository(
        provider_repository_id="1234",
        slug="someone-else/api",
        web_url="https://github.com/someone-else/api",
        default_branch="main",
        private=True,
    )
    handler = CreatePrivateRepositoryHandler(
        access, provider, AsyncMock(), AuthenticatedPrincipal(uuid4(), uuid4())
    )
    command = CreatePrivateRepositoryCommand(
        project_id=connection.project_id, connector_id=connection.id, name="api"
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "provider_repository_mismatch"
    access.associate_repository.assert_not_awaited()


def test_create_private_repository_requires_a_connected_project_connector():
    access = AsyncMock()
    error = HubApplicationError("connector_not_found", "Not found", kind="not_found")
    access.get_github_connection_access.side_effect = error
    provider = AsyncMock()
    handler = CreatePrivateRepositoryHandler(
        access, provider, AsyncMock(), AuthenticatedPrincipal(uuid4(), uuid4())
    )
    command = CreatePrivateRepositoryCommand(project_id=uuid4(), connector_id=uuid4(), name="api")

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value is error
    provider.create_private_repository.assert_not_awaited()
