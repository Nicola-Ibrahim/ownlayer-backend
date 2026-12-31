"""Transport responsibilities for the GitHub REST provider."""

import asyncio
import base64
import json
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from hub.application.interfaces.delivery import GitHubPullRequest
from hub.application.interfaces.source_control import GitHubInstallation
from hub.application.shared.errors import HubApplicationError

_MAX_GITHUB_LIST_PAGES = 100


class GitHubClient:
    def __init__(
        self,
        api_url: str = "https://api.github.com",
        *,
        app_id: str | None = None,
        app_private_key: str | None = None,
        oauth_client_id: str | None = None,
        oauth_client_secret: str | None = None,
        oauth_callback_url: str | None = None,
    ) -> None:
        if (app_id is None) != (app_private_key is None):
            raise ValueError("GitHub App ID and private key must be configured together.")
        if app_id is not None and not re.fullmatch(r"[0-9]{1,20}", app_id):
            raise ValueError("GitHub App ID is invalid.")
        self.api_url = api_url.rstrip("/")
        self._http = httpx.AsyncClient(base_url=self.api_url, timeout=20.0)
        self._redirecting_http = httpx.AsyncClient(
            base_url=self.api_url, timeout=20.0, follow_redirects=True
        )
        self._app_id = app_id
        self.oauth_client_id = oauth_client_id
        self.oauth_client_secret = oauth_client_secret
        self.oauth_callback_url = oauth_callback_url
        self._private_key: rsa.RSAPrivateKey | None = None
        if app_private_key is not None:
            try:
                private_key = serialization.load_pem_private_key(
                    app_private_key.encode("utf-8"), password=None
                )
            except (TypeError, ValueError) as error:
                raise ValueError("GitHub App private key is invalid.") from error
            if not isinstance(private_key, rsa.RSAPrivateKey):
                raise ValueError("GitHub App private key must use RSA.")
            self._private_key = private_key
        self._installation_tokens: dict[int, tuple[str, datetime]] = {}
        self._installation_token_lock = asyncio.Lock()

    @staticmethod
    def identifier(value: object) -> str:
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
            return value
        raise GitHubClient.invalid_response()

    @staticmethod
    def string(value: object) -> str:
        return value if isinstance(value, str) else ""

    @staticmethod
    def optional_string(value: object) -> str | None:
        return value if isinstance(value, str) else None

    @staticmethod
    def required_string(value: object) -> str:
        if isinstance(value, str) and value.strip():
            return value
        raise GitHubClient.invalid_response()

    @staticmethod
    def https(value: object) -> str:
        if isinstance(value, str) and value.startswith("https://"):
            return value
        raise GitHubClient.invalid_response()

    @classmethod
    def optional_https(cls, value: object) -> str | None:
        return None if value is None else cls.https(value)

    @staticmethod
    def datetime(value: object) -> datetime:
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is not None:
                    return parsed
            except ValueError:
                pass
        raise GitHubClient.invalid_response()

    async def request(
        self,
        credential: GitHubInstallation,
        method: str,
        path: str,
        *,
        params: dict[str, str | int | bool] | None = None,
        json: dict[str, object] | None = None,
        expected: set[int] | None = None,
    ) -> dict[str, object] | list[object]:
        try:
            async with asyncio.timeout(25):
                client, headers = await self.authenticated_client(credential)
                response = await client.request(
                    method, path, headers=headers, params=params, json=json
                )
        except (httpx.HTTPError, TimeoutError) as error:
            raise HubApplicationError(
                "provider_unavailable", "GitHub is unavailable", kind="unavailable"
            ) from error
        self.check_response(response, expected)
        if response.status_code == 204:
            return {}
        try:
            data = response.json()
        except ValueError as error:
            raise self.invalid_response() from error
        if not isinstance(data, dict | list):
            raise self.invalid_response()
        return data

    async def list_items(
        self,
        credential: GitHubInstallation,
        path: str,
        *,
        response_key: str | None = None,
        params: dict[str, str] | None = None,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[dict[str, object], ...]:
        if (offset is None) != (limit is None) or (offset is not None and offset < 0):
            raise ValueError("offset and limit must be provided together")
        if limit is not None and limit < 1:
            raise ValueError("limit must be positive")
        page = 1 if offset is None else offset // 100 + 1
        skip = 0 if offset is None else offset % 100
        if page > _MAX_GITHUB_LIST_PAGES:
            raise self.list_too_large()
        rows: list[dict[str, object]] = []
        while page <= _MAX_GITHUB_LIST_PAGES:
            request_params: dict[str, str | int | bool] = {"per_page": 100, "page": page}
            if params:
                request_params.update(params)
            data = await self.request(credential, "GET", path, params=request_params)
            items: tuple[dict[str, object], ...]
            if response_key is None:
                if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
                    raise self.invalid_response()
                items = cast(tuple[dict[str, object], ...], tuple(data))
            else:
                items = self.response_items(data, response_key)
            page_items = items[skip:]
            skip = 0
            if limit is None:
                rows.extend(page_items)
            else:
                rows.extend(page_items[: max(0, limit - len(rows))])
                if len(rows) >= limit:
                    break
            if len(items) < 100:
                break
            page += 1
        else:
            raise self.list_too_large()
        return tuple(rows)

    async def application_request(self, method: str, path: str) -> dict[str, object] | list[object]:
        try:
            async with asyncio.timeout(20):
                response = await self._http.request(method, path, headers=self.app_headers())
        except (httpx.HTTPError, TimeoutError) as error:
            raise HubApplicationError(
                "provider_unavailable", "GitHub is unavailable", kind="unavailable"
            ) from error
        self.check_response(response)
        try:
            data = response.json()
        except ValueError as error:
            raise self.invalid_response() from error
        if not isinstance(data, dict | list):
            raise self.invalid_response()
        return data

    async def authenticated_client(
        self, credential: GitHubInstallation, *, follow_redirects: bool = False
    ) -> tuple[httpx.AsyncClient, dict[str, str]]:
        if not isinstance(credential, GitHubInstallation):
            raise HubApplicationError(
                "connector_unavailable", "GitHub connector is unavailable", kind="unavailable"
            )
        token = await self._installation_access_token(credential.installation_id)
        return (self._redirecting_http if follow_redirects else self._http), {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def _installation_access_token(self, installation_id: int) -> str:
        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or not 1 <= installation_id <= 9_223_372_036_854_775_807
        ):
            raise HubApplicationError(
                "connector_credential_invalid", "GitHub installation is invalid", kind="invalid"
            )
        now = datetime.now(UTC)
        async with self._installation_token_lock:
            cached = self._installation_tokens.get(installation_id)
            if cached is not None and cached[1] > now + timedelta(minutes=1):
                return cached[0]
            try:
                response = await self._http.post(
                    f"/app/installations/{installation_id}/access_tokens",
                    headers=self.app_headers(),
                )
            except httpx.HTTPError as error:
                raise HubApplicationError(
                    "provider_unavailable", "GitHub is unavailable", kind="unavailable"
                ) from error
            self.check_response(response, {201})
            try:
                payload = self.response_object(response.json())
                token = payload.get("token")
                expires_at = self.datetime(payload.get("expires_at"))
            except (HubApplicationError, ValueError) as error:
                raise self.invalid_response() from error
            if not isinstance(token, str) or not token or expires_at <= now:
                raise self.invalid_response()
            self._installation_tokens[installation_id] = (token, expires_at)
            return token

    def app_headers(self) -> dict[str, str]:
        if self._app_id is None or self._private_key is None:
            raise HubApplicationError(
                "github_app_not_configured",
                "GitHub App authentication is not configured",
                kind="unavailable",
            )
        issued_at = int(time.time()) - 60
        header = self.base64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claims = self.base64url(
            json.dumps(
                {"iat": issued_at, "exp": issued_at + 540, "iss": self._app_id},
                separators=(",", ":"),
            ).encode()
        )
        signing_input = f"{header}.{claims}".encode("ascii")
        signature = self._private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return {
            "Authorization": f"Bearer {header}.{claims}.{self.base64url(signature)}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    @staticmethod
    def base64url(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    @staticmethod
    def check_response(response: httpx.Response, expected: set[int] | None = None) -> None:
        expected = expected or {200}
        if response.status_code in expected:
            return
        if response.status_code == 404:
            raise HubApplicationError(
                "provider_resource_not_found", "GitHub resource was not found", kind="not_found"
            )
        if response.status_code in {401, 403}:
            raise HubApplicationError(
                "provider_access_denied", "GitHub denied connector access", kind="forbidden"
            )
        if response.status_code == 422:
            raise HubApplicationError(
                "providerrequest_invalid", "GitHub rejected the request", kind="invalid"
            )
        raise HubApplicationError(
            "provider_unavailable", "GitHub request could not be completed", kind="upstream_failure"
        )

    @staticmethod
    def response_items(
        data: dict[str, object] | list[object], key: str
    ) -> tuple[dict[str, object], ...]:
        rows = data.get(key) if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
            raise GitHubClient.invalid_response()
        return tuple(rows)

    @staticmethod
    def response_object(data: dict[str, object] | list[object]) -> dict[str, object]:
        if not isinstance(data, dict):
            raise GitHubClient.invalid_response()
        return data

    @staticmethod
    def invalid_response() -> HubApplicationError:
        return HubApplicationError(
            "provider_response_invalid", "GitHub response was invalid", kind="upstream_failure"
        )

    @staticmethod
    def list_too_large() -> HubApplicationError:
        return HubApplicationError(
            "provider_list_too_large",
            "GitHub collection exceeds the supported pagination limit",
            kind="response_too_large",
        )

    @classmethod
    def pull_request(cls, row: dict[str, object]) -> GitHubPullRequest:
        head = row.get("head")
        if not isinstance(head, dict):
            raise cls.invalid_response()
        number = row.get("number")
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise cls.invalid_response()
        state = row.get("state")
        if state == "open":
            parsed_state = "open"
        elif state == "closed":
            parsed_state = "closed"
        else:
            raise cls.invalid_response()
        commit_sha = head.get("sha")
        if not isinstance(commit_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", commit_sha):
            raise cls.invalid_response()
        return GitHubPullRequest(
            number=number,
            title=cls.required_string(row.get("title")),
            state=cast(Literal["open", "closed"], parsed_state),
            head_branch=cls.required_string(head.get("ref")),
            head_commit_sha=commit_sha,
            web_url=cls.https(row.get("html_url")),
            created_at=cls.datetime(row.get("created_at")),
            updated_at=cls.datetime(row.get("updated_at")),
        )

    @staticmethod
    def archive_too_large() -> HubApplicationError:
        return HubApplicationError(
            "source_archive_too_large",
            "ConnectedRepository source exceeds size limits",
            kind="response_too_large",
        )

    async def aclose(self) -> None:
        await self._redirecting_http.aclose()
        await self._http.aclose()
