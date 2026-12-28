import asyncio
from unittest.mock import AsyncMock

import pytest

from hub.application.interfaces.source_control import GitHubInstallation
from hub.infra.source_control.github.authorization import GitHubAuthorization
from hub.integrations.github.client import GitHubClient


@pytest.mark.parametrize("permission", ["write", "maintain", "admin"])
def test_authorizing_github_user_requires_repository_write_permission(permission: str):
    client = GitHubClient()
    github = GitHubAuthorization(client)
    client.request = AsyncMock(return_value={"permission": permission, "user": {"id": 456}})

    allowed = asyncio.run(
        github.has_repository_write_access(
            GitHubInstallation(installation_id=123), "owner/repo", 456, "octocat"
        )
    )

    assert allowed is True
    client.request.assert_awaited_once_with(
        GitHubInstallation(installation_id=123),
        "GET",
        "/repos/owner/repo/collaborators/octocat/permission",
    )


@pytest.mark.parametrize("permission", ["read", "triage", "none", None])
def test_authorizing_github_user_without_write_permission_is_rejected(permission: str | None):
    client = GitHubClient()
    github = GitHubAuthorization(client)
    client.request = AsyncMock(return_value={"permission": permission, "user": {"id": 456}})

    allowed = asyncio.run(
        github.has_repository_write_access(
            GitHubInstallation(installation_id=123), "owner/repo", 456, "octocat"
        )
    )

    assert allowed is False


def test_invalid_repository_and_user_fail_closed():
    client = GitHubClient()
    github = GitHubAuthorization(client)
    client.request = AsyncMock(return_value={"permission": "admin"})

    allowed = asyncio.run(
        github.has_repository_write_access(
            GitHubInstallation(installation_id=123), "../repo", 456, ""
        )
    )

    assert allowed is False
    client.request.assert_not_awaited()


def test_authorizing_github_user_requires_response_identity_to_match_stored_id():
    client = GitHubClient()
    github = GitHubAuthorization(client)
    client.request = AsyncMock(return_value={"permission": "admin", "user": {"id": 999}})

    allowed = asyncio.run(
        github.has_repository_write_access(
            GitHubInstallation(installation_id=123), "owner/repo", 456, "octocat"
        )
    )

    assert allowed is False


@pytest.mark.parametrize("response_user_id", [True, "456", None, 999])
def test_authorizing_github_user_rejects_non_numeric_or_mismatched_response_identity(
    response_user_id,
):
    client = GitHubClient()
    github = GitHubAuthorization(client)
    client.request = AsyncMock(
        return_value={"permission": "admin", "user": {"id": response_user_id}}
    )

    allowed = asyncio.run(
        github.has_repository_write_access(
            GitHubInstallation(installation_id=123), "owner/repo", 456, "octocat"
        )
    )

    assert allowed is False
