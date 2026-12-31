"""HTTP adapter for the OPA decision API."""

import asyncio
from collections.abc import AsyncIterator
from typing import Literal, cast
from urllib.parse import urlsplit

import httpx
from dishka import Provider, Scope, provide

from backend_core.authorization.contracts import (
    AuthorizationDecision,
    AuthorizationDecisionPort,
    AuthorizationRequest,
    AuthorizationUnavailable,
)
from backend_settings import BackendSettings


class OpaAuthorizationClient(AuthorizationDecisionPort):
    def __init__(self, base_url: str, client: httpx.AsyncClient, timeout: float = 2.0) -> None:
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("OPA endpoint must be an HTTP URL")
        self._url = base_url.rstrip("/") + "/v1/data/devops/authorization/decision"
        self._client = client
        self._timeout = timeout

    async def evaluate(self, request: AuthorizationRequest) -> AuthorizationDecision:
        resource: dict[str, str | bool | None] = {
            "kind": request.resource_kind,
            "id": str(request.resource_id) if request.resource_id else None,
            "project_id": str(request.project_id) if request.project_id else None,
            "owner_id": str(request.owner_id) if request.owner_id else None,
            "organization_id": str(request.organization_id) if request.organization_id else None,
        }
        if request.target_exists is not None:
            resource["exists"] = request.target_exists
        if request.repository_role is not None:
            resource["repository_role"] = request.repository_role
        if request.invited_user_id is not None:
            resource["invited_user_id"] = str(request.invited_user_id)
        payload = {
            "input": {
                "subject": {
                    "id": str(request.subject_id),
                    "type": request.subject_type,
                    "project_role": request.role,
                    "organization_role": request.organization_role,
                },
                "action": request.action,
                "resource": resource,
                "requested_project_id": (
                    str(request.requested_project_id) if request.requested_project_id else None
                ),
                "organization_id": (
                    str(request.organization_id) if request.organization_id else None
                ),
            }
        }
        try:
            async with asyncio.timeout(self._timeout):
                response = await self._client.post(self._url, json=payload, timeout=self._timeout)
            response.raise_for_status()
            body = response.json()
            result = body.get("result") if isinstance(body, dict) else None
            if not isinstance(result, dict) or type(result.get("allow")) is not bool:
                raise AuthorizationUnavailable("OPA returned an invalid decision")
            revision = result.get("policy_revision")
            if not isinstance(revision, str) or not revision:
                raise AuthorizationUnavailable("OPA returned an invalid decision")
            reason = result.get("reason")
            if reason is not None and (not isinstance(reason, str) or not reason):
                raise AuthorizationUnavailable("OPA returned an invalid decision")
            visibility = result.get("visibility")
            if visibility is not None and visibility not in {"all", "assigned"}:
                raise AuthorizationUnavailable("OPA returned an invalid decision")
            return AuthorizationDecision(
                result["allow"],
                revision,
                reason,
                cast(Literal["all", "assigned"] | None, visibility),
            )
        except AuthorizationUnavailable:
            raise
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError) as exc:
            raise AuthorizationUnavailable("OPA decision is unavailable") from exc


class AuthorizationProvider(Provider):
    def __init__(self) -> None:
        super().__init__(scope=Scope.APP)

    @provide(provides=AuthorizationDecisionPort)
    async def opa_client(self, settings: BackendSettings) -> AsyncIterator[OpaAuthorizationClient]:
        async with httpx.AsyncClient(trust_env=False) as client:
            yield OpaAuthorizationClient(settings.opa_url, client)
