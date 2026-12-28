"""GitHub App installation and interactive user authorization verification."""

import asyncio
from typing import Literal, cast

import httpx

from hub.application.interfaces.source_control import (
    GitHubAuthorizedUser,
    GitHubInstallation,
    GitHubInstallationAccount,
)
from hub.application.shared.errors import HubApplicationError
from hub.integrations.github.client import GitHubClient

_AUTHORIZATION_VERIFICATION_TIMEOUT_SECONDS = 30


class GitHubAuthorization:
    def __init__(self, client: GitHubClient) -> None:
        self.client = client

    async def verify_installation(self, installation_id: int) -> GitHubInstallationAccount:
        login, account_type, account_id, suspended = await self._installation_account_details(
            installation_id
        )
        return GitHubInstallationAccount(
            installation_id, account_id, login, suspended, account_type
        )

    async def verify_authorized_installation(
        self, *, code: str, verifier: str, installation_id: int
    ) -> GitHubAuthorizedUser | None:
        """Verify the one-time OAuth user token and return the installation author."""
        transport = self.client
        if (
            not transport.oauth_client_id
            or not transport.oauth_client_secret
            or not transport.oauth_callback_url
        ):
            raise HubApplicationError(
                "github_app_not_configured",
                "GitHub authorization is not configured",
                kind="unavailable",
            )
        try:
            async with asyncio.timeout(_AUTHORIZATION_VERIFICATION_TIMEOUT_SECONDS):
                async with httpx.AsyncClient(timeout=20.0) as client:
                    response = await client.post(
                        "https://github.com/login/oauth/access_token",
                        headers={"Accept": "application/json"},
                        data={
                            "client_id": transport.oauth_client_id,
                            "client_secret": transport.oauth_client_secret,
                            "code": code,
                            "redirect_uri": transport.oauth_callback_url,
                            "code_verifier": verifier,
                        },
                    )
                    GitHubClient.check_response(response)
                    payload = GitHubClient.response_object(response.json())
                    token = payload.get("access_token")
                    if not isinstance(token, str) or not token.startswith("ghu_"):
                        return None
                    headers = {
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github+json",
                    }
                    user = await client.get(f"{transport.api_url}/user", headers=headers)
                    GitHubClient.check_response(user)
                    user_data = GitHubClient.response_object(user.json())
                    user_id = user_data.get("id")
                    login = user_data.get("login")
                    if (
                        isinstance(user_id, bool)
                        or not isinstance(user_id, int)
                        or user_id < 1
                        or not isinstance(login, str)
                        or not login
                    ):
                        return None
                    for page in range(1, 21):
                        installations = await client.get(
                            f"{transport.api_url}/user/installations",
                            headers=headers,
                            params={"per_page": 100, "page": page},
                        )
                        GitHubClient.check_response(installations)
                        values = GitHubClient.response_object(installations.json()).get(
                            "installations"
                        )
                        if not isinstance(values, list):
                            return None
                        if any(
                            isinstance(item, dict) and item.get("id") == installation_id
                            for item in values
                        ):
                            return GitHubAuthorizedUser(user_id, login)
                        if len(values) < 100:
                            break
                    return None
        except (httpx.HTTPError, TimeoutError) as error:
            raise HubApplicationError(
                "provider_unavailable", "GitHub is unavailable", kind="unavailable"
            ) from error

    async def has_repository_write_access(
        self,
        installation: GitHubInstallation,
        repository: str,
        user_id: int,
        username: str,
    ) -> bool:
        from urllib.parse import quote

        from hub.application.shared.errors import HubApplicationError

        if (
            not isinstance(repository, str)
            or repository.count("/") != 1
            or isinstance(user_id, bool)
            or not isinstance(user_id, int)
            or user_id < 1
            or not isinstance(username, str)
            or not username
        ):
            return False
        try:
            data = await self.client.request(
                installation,
                "GET",
                f"/repos/{repository}/collaborators/{quote(username, safe='')}/permission",
            )
        except HubApplicationError as error:
            if error.kind in {"not_found", "forbidden"}:
                return False
            raise
        response = self.client.response_object(data)
        user = response.get("user")
        response_user_id = user.get("id") if isinstance(user, dict) else None
        if (
            isinstance(response_user_id, bool)
            or not isinstance(response_user_id, int)
            or response_user_id != user_id
        ):
            return False
        return response.get("permission") in {"write", "maintain", "admin"}

    async def _installation_account_details(
        self, installation_id: int
    ) -> tuple[str, Literal["User", "Organization"], int, bool]:
        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or not 1 <= installation_id <= 9_223_372_036_854_775_807
        ):
            raise HubApplicationError(
                "connector_credential_invalid", "GitHub installation is invalid", kind="invalid"
            )
        transport = self.client
        try:
            async with asyncio.timeout(20):
                async with httpx.AsyncClient(base_url=transport.api_url, timeout=15.0) as client:
                    response = await client.get(
                        f"/app/installations/{installation_id}",
                        headers=transport.app_headers(),
                    )
        except (httpx.HTTPError, TimeoutError) as error:
            raise HubApplicationError(
                "provider_unavailable", "GitHub is unavailable", kind="unavailable"
            ) from error
        GitHubClient.check_response(response)
        installation = GitHubClient.response_object(response.json())
        account = installation.get("account")
        if not isinstance(account, dict):
            raise GitHubClient.invalid_response()
        login = account.get("login")
        account_type = account.get("type")
        account_id = account.get("id")
        suspended = installation.get("suspended_at") is not None
        if (
            not isinstance(login, str)
            or not login
            or account_type not in {"User", "Organization"}
            or isinstance(account_id, bool)
            or not isinstance(account_id, int)
            or account_id < 1
        ):
            raise GitHubClient.invalid_response()
        return login, cast(Literal["User", "Organization"], account_type), account_id, suspended
