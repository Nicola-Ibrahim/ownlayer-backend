import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hub.application.interfaces.source_control import (
    GitHubInstallation,
    RepositoryProviderContext,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)
from hub.application.source_control.repositories.list_branches import (
    ListBranchesHandler,
    ListBranchesQuery,
)
from hub.domain.errors import DomainError
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug


def _repository(project_id, connector_id, *, connected=True):
    return ConnectedRepository(
        id=uuid4(),
        project_id=project_id,
        connection_id=connector_id,
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("owner/repository"),
        web_url="https://github.com/owner/repository",
        default_branch="main",
        connected=connected,
    )


def test_repository_provider_access_resolves_scoped_domain_records_and_credential():
    project_id, repository_id, connector_id = uuid4(), uuid4(), uuid4()
    domain_repository = _repository(project_id, connector_id)
    connector = SourceControlConnection(
        connector_id,
        project_id,
        SourceControlProvider.GITHUB,
        "owner",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    credential = GitHubInstallation(installation_id=456)
    repository = AsyncMock()
    repository.get_repository_provider_context.return_value = RepositoryProviderContext(
        repository_slug=domain_repository.slug.value,
        repository_connected=True,
        connector_connected=True,
        installation_id=connector.installation_id,
    )

    access = asyncio.run(
        get_repository_provider_access(
            repository, project_id=project_id, repository_id=repository_id
        )
    )

    assert access.slug == "owner/repository"
    assert access.installation == credential
    repository.get_repository_provider_context.assert_awaited_once_with(
        project_id=project_id, repository_id=repository_id
    )


def test_provider_query_uses_constructor_injected_queries():
    project_id, repository_id = uuid4(), uuid4()
    queries = AsyncMock()
    queries.get_repository_provider_context.return_value = RepositoryProviderContext(
        repository_slug="owner/repository",
        repository_connected=True,
        connector_connected=True,
        installation_id=456,
    )
    github = AsyncMock()
    github.list_branches.return_value = ()
    handler = ListBranchesHandler(queries, github)

    result = asyncio.run(
        handler.execute(ListBranchesQuery(project_id=project_id, repository_id=repository_id))
    )

    assert result.items == ()
    queries.get_repository_provider_context.assert_awaited_once_with(
        project_id=project_id, repository_id=repository_id
    )
    github.list_branches.assert_awaited_once_with(
        GitHubInstallation(installation_id=456), "owner/repository", offset=0, limit=51
    )


def test_repository_provider_access_rejects_missing_repository_before_connector_lookup():
    project_id, repository_id = uuid4(), uuid4()
    repository = AsyncMock()
    repository.get_repository_provider_context.return_value = None

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            get_repository_provider_access(
                repository, project_id=project_id, repository_id=repository_id
            )
        )

    assert error.value.code == "repository_not_found"
    repository.get_repository_provider_context.assert_awaited_once()


def test_repository_provider_access_rejects_disconnected_connector_before_secret_read():
    project_id, connector_id = uuid4(), uuid4()
    domain_repository = _repository(project_id, connector_id)
    repository = AsyncMock()
    repository.get_repository_provider_context.return_value = RepositoryProviderContext(
        repository_slug=domain_repository.slug.value,
        repository_connected=True,
        connector_connected=False,
        installation_id=456,
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            get_repository_provider_access(
                repository, project_id=project_id, repository_id=domain_repository.id
            )
        )

    assert error.value.code == "connector_disconnected"


def test_connected_source_control_connection_always_has_installation_identity():
    with pytest.raises(DomainError):
        SourceControlConnection(
            uuid4(),
            uuid4(),
            SourceControlProvider.GITHUB,
            "owner",
            uuid4(),
            installation_id=None,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
        )


@pytest.mark.parametrize(
    ("context", "expected_code"),
    [
        (
            RepositoryProviderContext("owner/repository", False, True, 456),
            "repository_disconnected",
        ),
        (
            RepositoryProviderContext("owner/repository", True, None, None),
            "connector_not_found",
        ),
        (
            RepositoryProviderContext("owner/repository", True, False, None),
            "connector_disconnected",
        ),
        (
            RepositoryProviderContext("owner/repository", True, True, None),
            "connector_credential_unavailable",
        ),
    ],
)
def test_repository_provider_access_fails_closed_for_incomplete_context(context, expected_code):
    queries = AsyncMock()
    queries.get_repository_provider_context.return_value = context

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            get_repository_provider_access(queries, project_id=uuid4(), repository_id=uuid4())
        )

    assert error.value.code == expected_code
