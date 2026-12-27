import asyncio
from unittest.mock import AsyncMock, call
from uuid import uuid4

import pytest

from hub.application.interfaces.source_control import (
    GitHubConnectionAccess,
    GitHubInstallation,
    GitHubRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.disconnect_github import (
    DisconnectGitHubCommand,
    DisconnectGitHubHandler,
)
from hub.application.source_control.repositories.connect_repository import (
    ConnectRepositoryCommand,
    ConnectRepositoryHandler,
)
from hub.application.source_control.repositories.disconnect_repository import (
    DisconnectRepositoryCommand,
    DisconnectRepositoryHandler,
)
from hub.application.source_control.repositories.repository_association import associate_repository
from hub.domain.errors import DomainError
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from identity.contracts import AuthenticatedPrincipal


def test_disconnect_handler_persists_domain_lifecycle_without_deleting_identity() -> None:
    integration = SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    repositories = (
        integration.connect_repository(
            repository_id=uuid4(),
            provider_repository_id="123",
            slug="owner/repository",
            web_url="https://github.com/owner/repository",
            default_branch="main",
        ),
    )
    repository = AsyncMock()
    repository.get_source_control_connection.return_value = integration
    repository.list_repositories_for_connector.return_value = repositories
    repository.save_repository.return_value = True
    repository.disconnect_source_control.return_value = True
    handler = DisconnectGitHubHandler(repository, repository)

    result = asyncio.run(
        handler.execute(
            DisconnectGitHubCommand(project_id=integration.project_id, connector_id=integration.id)
        )
    )

    persisted = repository.disconnect_source_control.await_args.args[0]
    assert not persisted.connected
    assert persisted.id == integration.id
    assert persisted.project_id == integration.project_id
    assert result.connector_id == integration.id
    disconnected_repository = repository.save_repository.await_args.args[0]
    assert disconnected_repository.id == repositories[0].id
    assert not disconnected_repository.connected
    repository.list_repositories_for_connector.assert_awaited_once_with(
        project_id=integration.project_id, connector_id=integration.id, for_update=True
    )
    repository.revoke_all_repository_access.assert_awaited_once_with(
        project_id=integration.project_id, repository_id=repositories[0].id
    )
    assert repository.mock_calls == [
        call.get_source_control_connection(
            project_id=integration.project_id, connector_id=integration.id, for_update=True
        ),
        call.list_repositories_for_connector(
            project_id=integration.project_id, connector_id=integration.id, for_update=True
        ),
        call.save_repository(disconnected_repository),
        call.revoke_all_repository_access(
            project_id=integration.project_id,
            repository_id=repositories[0].id,
        ),
        call.disconnect_source_control(persisted),
    ]


def test_disconnect_handler_clears_grants_for_already_disconnected_repositories() -> None:
    integration = SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    disconnected_repository = integration.connect_repository(
        repository_id=uuid4(),
        provider_repository_id="123",
        slug="owner/repository",
        web_url="https://github.com/owner/repository",
        default_branch="main",
    ).disconnect()
    repository = AsyncMock()
    repository.get_source_control_connection.return_value = integration.disconnect()
    repository.list_repositories_for_connector.return_value = (disconnected_repository,)

    asyncio.run(
        DisconnectGitHubHandler(repository, repository).execute(
            DisconnectGitHubCommand(project_id=integration.project_id, connector_id=integration.id)
        )
    )

    repository.save_repository.assert_awaited_once_with(disconnected_repository)
    repository.revoke_all_repository_access.assert_awaited_once_with(
        project_id=integration.project_id, repository_id=disconnected_repository.id
    )


def test_disconnect_handler_reports_missing_connector_at_application_boundary() -> None:
    repository = AsyncMock()
    repository.get_source_control_connection.return_value = None

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            DisconnectGitHubHandler(repository, repository).execute(
                DisconnectGitHubCommand(project_id=uuid4(), connector_id=uuid4())
            )
        )

    assert error.value.code == "connector_not_found"
    repository.list_repositories_for_connector.assert_not_awaited()


def test_provider_integration_can_only_reconnect_after_disconnection() -> None:
    integration = SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )

    with pytest.raises(DomainError):
        integration.reconnect(
            connected_by=uuid4(),
            installation_id=456,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
            account_login="owner",
        )

    reconnected = integration.disconnect().reconnect(
        connected_by=uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
        account_login="owner",
    )
    assert reconnected.connected
    assert reconnected.id == integration.id
    assert reconnected.account_login == integration.account_login


def test_connect_repository_queries_provider_then_associates_local_repository() -> None:
    integration = SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    access = AsyncMock()
    access.get_github_connection_access.return_value = GitHubConnectionAccess(
        connection=integration,
        installation=GitHubInstallation(installation_id=456),
        authorizing_user_id=987654,
        authorizing_user_login="octocat",
    )
    access.associate_repository.side_effect = lambda candidate, **_kwargs: candidate
    provider = AsyncMock()
    provider.get_repository.return_value = GitHubRepository(
        provider_repository_id="123",
        slug="owner/repository",
        web_url="https://github.com/owner/repository",
        default_branch="main",
        private=True,
    )
    authorization = AsyncMock()
    authorization.has_repository_write_access.return_value = True
    principal = AuthenticatedPrincipal(uuid4(), uuid4())
    handler = ConnectRepositoryHandler(access, provider, authorization, principal)
    command = ConnectRepositoryCommand(
        project_id=integration.project_id,
        connector_id=integration.id,
        provider_repository_id="123",
    )

    result = asyncio.run(handler.execute(command))

    provider.get_repository.assert_awaited_once_with(GitHubInstallation(installation_id=456), "123")
    candidate = access.associate_repository.await_args.args[0]
    assert candidate.project_id == integration.project_id
    assert candidate.connection_id == integration.id
    assert result.id == candidate.id
    assert result.slug == "owner/repository"


def test_repository_association_revalidates_disconnected_connector() -> None:
    integration = SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    connection_repository = AsyncMock()
    connection_repository.get_source_control_connection.return_value = integration.disconnect()
    candidate = integration.connect_repository(
        repository_id=uuid4(),
        provider_repository_id="123",
        slug="owner/repository",
        web_url="https://github.com/owner/repository",
        default_branch="main",
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            associate_repository(
                connection_repository,
                AsyncMock(),
                candidate,
                allow_existing=False,
                conflict_message="already connected",
            )
        )

    assert error.value.code == "connector_disconnected"


def test_connect_repository_fails_closed_when_authorizing_user_lacks_write_permission() -> None:
    integration = SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    access = AsyncMock()
    access.get_github_connection_access.return_value = GitHubConnectionAccess(
        connection=integration,
        installation=GitHubInstallation(installation_id=456),
        authorizing_user_id=987654,
        authorizing_user_login="octocat",
    )
    provider = AsyncMock()
    provider.get_repository.return_value = GitHubRepository(
        provider_repository_id="123",
        slug="owner/repository",
        web_url="https://github.com/owner/repository",
        default_branch="main",
        private=True,
    )
    authorization = AsyncMock()
    authorization.has_repository_write_access.return_value = False
    handler = ConnectRepositoryHandler(
        access, provider, authorization, AuthenticatedPrincipal(uuid4(), uuid4())
    )
    command = ConnectRepositoryCommand(
        project_id=integration.project_id,
        connector_id=integration.id,
        provider_repository_id="123",
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.execute(command))

    assert error.value.code == "github_repository_access_denied"
    access.associate_repository.assert_not_awaited()


def test_connect_repository_rejects_access_snapshot_outside_requested_scope() -> None:
    integration = SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    access = AsyncMock()
    access.get_github_connection_access.return_value = GitHubConnectionAccess(
        connection=integration,
        installation=GitHubInstallation(installation_id=456),
        authorizing_user_id=987654,
        authorizing_user_login="octocat",
    )
    provider = AsyncMock()
    handler = ConnectRepositoryHandler(
        access, provider, AsyncMock(), AuthenticatedPrincipal(uuid4(), uuid4())
    )
    command = ConnectRepositoryCommand(
        project_id=uuid4(), connector_id=integration.id, provider_repository_id="123"
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.execute(command))

    assert error.value.code == "provider_repository_mismatch"
    provider.get_repository.assert_not_awaited()


def test_repository_association_maps_concurrent_insert_conflict() -> None:
    integration = SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    connections = AsyncMock()
    connections.get_source_control_connection.return_value = integration
    repositories = AsyncMock()
    repositories.get_repository_by_provider_id.return_value = None
    repositories.connect_repository.return_value = False
    candidate = integration.connect_repository(
        repository_id=uuid4(),
        provider_repository_id="123",
        slug="owner/repository",
        web_url="https://github.com/owner/repository",
        default_branch="main",
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            associate_repository(
                connections,
                repositories,
                candidate,
                allow_existing=False,
                conflict_message="already connected",
            )
        )

    assert error.value.code == "repository_already_connected"


def test_repository_disconnect_revokes_access_but_keeps_domain_identity() -> None:
    integration = SourceControlConnection(
        uuid4(),
        uuid4(),
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    repository_state = integration.connect_repository(
        repository_id=uuid4(),
        provider_repository_id="123",
        slug="owner/repository",
        web_url="https://github.com/owner/repository",
        default_branch="main",
    )
    repository = AsyncMock()
    repository.get_repository_state.return_value = repository_state
    handler = DisconnectRepositoryHandler(repository)

    result = asyncio.run(
        handler.execute(
            DisconnectRepositoryCommand(
                project_id=integration.project_id, repository_id=repository_state.id
            )
        )
    )

    persisted = repository.save_repository.await_args.args[0]
    assert not persisted.connected
    assert persisted.id == repository_state.id
    repository.revoke_all_repository_access.assert_awaited_once_with(
        project_id=integration.project_id, repository_id=repository_state.id
    )
    assert result.repository_id == repository_state.id
