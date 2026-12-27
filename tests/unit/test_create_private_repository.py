import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hub.application.interfaces.source_control import GitHubInstallation, GitHubRepository
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.create import (
    CreatePrivateRepositoryCommand,
    CreatePrivateRepositoryHandler,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider


def test_create_private_repository_creates_remotely_then_persists_scoped_repository():
    project_id, connector_id, owner_id = uuid4(), uuid4(), uuid4()
    integration = SourceControlConnection(
        connector_id,
        project_id,
        SourceControlProvider.GITHUB,
        "customer",
        owner_id,
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    repository = AsyncMock()
    repository.get_source_control_connection.return_value = integration
    credential = GitHubInstallation(installation_id=456)
    repository.get_installation.return_value = credential
    repository.get_repository_by_provider_id.return_value = None
    repository.connect_repository.return_value = True
    github = AsyncMock()
    github.list_repositories.return_value = ()
    github.create_private_repository.return_value = GitHubRepository(
        provider_repository_id="1234",
        slug="customer/api",
        web_url="https://github.com/customer/api",
        default_branch="main",
        private=True,
    )
    handler = CreatePrivateRepositoryHandler(repository, repository, github, github)
    command = CreatePrivateRepositoryCommand(
        project_id=project_id,
        connector_id=connector_id,
        name="api",
        description="API service",
    )

    external_call = asyncio.run(handler.prepare(command))
    created = asyncio.run(external_call.execute())
    result = asyncio.run(handler.persist(command, created))

    github.create_private_repository.assert_awaited_once_with(
        credential, "customer", "api", "API service"
    )
    repository.connect_repository.assert_awaited_once_with(created)
    assert result.project_id == project_id
    assert result.connector_id == connector_id
    assert result.slug == "customer/api"
    assert created.project_id == project_id
    assert created.connection_id == connector_id


def test_create_private_repository_requires_a_connected_project_connector():
    repository = AsyncMock()
    repository.get_source_control_connection.return_value = None
    github = AsyncMock()
    handler = CreatePrivateRepositoryHandler(repository, repository, github, github)
    command = CreatePrivateRepositoryCommand(project_id=uuid4(), connector_id=uuid4(), name="api")

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.prepare(command))

    assert failure.value.code == "connector_not_found"
    github.create_private_repository.assert_not_awaited()


def test_create_private_repository_recovers_a_private_repository_after_retry():
    project_id, connector_id, owner_id = uuid4(), uuid4(), uuid4()
    repository = AsyncMock()
    repository.get_source_control_connection.return_value = SourceControlConnection(
        connector_id,
        project_id,
        SourceControlProvider.GITHUB,
        "customer",
        owner_id,
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    repository.get_installation.return_value = GitHubInstallation(installation_id=456)
    github = AsyncMock()
    github.list_repositories.return_value = (
        GitHubRepository(
            provider_repository_id="1234",
            slug="customer/api",
            web_url="https://github.com/customer/api",
            default_branch="main",
            private=True,
        ),
    )
    handler = CreatePrivateRepositoryHandler(repository, repository, github, github)
    command = CreatePrivateRepositoryCommand(
        project_id=project_id, connector_id=connector_id, name="api"
    )

    call = asyncio.run(handler.prepare(command))
    created = asyncio.run(call.execute())

    github.create_private_repository.assert_not_awaited()
    assert created.slug.value == "customer/api"
