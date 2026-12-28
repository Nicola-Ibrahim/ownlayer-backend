import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hub.application.interfaces.source_control import (
    GitHubAvailableRepositoryPage,
    GitHubInstallation,
    GitHubRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.list_available_repositories import (
    ListAvailableRepositoriesHandler,
    ListAvailableRepositoriesQuery,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider


def test_available_repository_listing_excludes_connected_repositories_only():
    project_id, connector_id = uuid4(), uuid4()
    credential = GitHubInstallation(installation_id=456)
    connections = AsyncMock()
    connections.get_source_control_connection.return_value = SourceControlConnection(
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
    repositories = AsyncMock()
    repositories.connected_provider_repository_ids.return_value = frozenset({"connected-id"})
    credential = GitHubInstallation(installation_id=456)
    github_repositories = AsyncMock()
    github_repositories.list_available_repositories.return_value = GitHubAvailableRepositoryPage(
        repositories=(
            GitHubRepository(
                provider_repository_id="disconnected-id",
                slug="team/disconnected",
                web_url="https://github.com/team/disconnected",
                default_branch="main",
                private=False,
            ),
        ),
        has_more=False,
        next_offset=None,
    )
    handler = ListAvailableRepositoriesHandler(connections, repositories, github_repositories)
    result = asyncio.run(
        handler.execute(
            ListAvailableRepositoriesQuery(project_id=project_id, connector_id=connector_id)
        )
    )

    assert [item.provider_repository_id for item in result.items] == ["disconnected-id"]
    connections.get_source_control_connection.assert_awaited_once_with(
        project_id=project_id, connector_id=connector_id
    )
    github_repositories.list_available_repositories.assert_awaited_once_with(
        credential,
        github_user_id=987654,
        github_user_login="octocat",
        connected_provider_repository_ids=frozenset({"connected-id"}),
        offset=0,
        limit=50,
    )


def test_available_repository_pages_resume_from_provider_cursor():
    project_id, connector_id = uuid4(), uuid4()
    connections = AsyncMock()
    connections.get_source_control_connection.return_value = SourceControlConnection(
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
    repositories = AsyncMock()
    repositories.connected_provider_repository_ids.return_value = frozenset()
    all_repositories = tuple(
        GitHubRepository(
            provider_repository_id=str(index),
            slug=f"team/repository-{index}",
            web_url=f"https://github.com/team/repository-{index}",
            default_branch="main",
            private=True,
        )
        for index in range(3)
    )
    github_repositories = AsyncMock()
    github_repositories.list_available_repositories.side_effect = lambda _credential, **kwargs: (
        GitHubAvailableRepositoryPage(
            repositories=(all_repositories[kwargs["offset"]],),
            has_more=kwargs["offset"] < 2,
            next_offset=kwargs["offset"] + 1 if kwargs["offset"] < 2 else None,
        )
    )
    handler = ListAvailableRepositoriesHandler(connections, repositories, github_repositories)

    async def get_page(offset):
        return await handler.execute(
            ListAvailableRepositoriesQuery(
                project_id=project_id, connector_id=connector_id, offset=offset, limit=1
            )
        )

    first_page = asyncio.run(get_page(0))
    second_page = asyncio.run(get_page(first_page.next_offset))
    final_page = asyncio.run(get_page(second_page.next_offset))

    assert [item.provider_repository_id for item in first_page.items] == ["0"]
    assert first_page.has_more and first_page.next_offset == 1
    assert [item.provider_repository_id for item in second_page.items] == ["1"]
    assert second_page.has_more and second_page.next_offset == 2
    assert [item.provider_repository_id for item in final_page.items] == ["2"]
    assert not final_page.has_more and final_page.next_offset is None


def test_available_repository_listing_rejects_missing_connector_before_loading_credential():
    connections = AsyncMock()
    error = HubApplicationError("connector_not_found", "Not found", kind="not_found")
    connections.get_source_control_connection.side_effect = error
    handler = ListAvailableRepositoriesHandler(connections, AsyncMock(), AsyncMock())

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(
            handler.execute(
                ListAvailableRepositoriesQuery(project_id=uuid4(), connector_id=uuid4())
            )
        )

    assert failure.value is error
