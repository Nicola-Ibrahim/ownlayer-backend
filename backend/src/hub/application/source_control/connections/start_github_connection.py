"""Start a browser-bound GitHub App installation authorization."""

import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from urllib.parse import quote, urlencode
from uuid import UUID

from pydantic import BaseModel, ConfigDict, SecretStr

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.source_control import (
    GitHubAuthorizationAttemptStore,
    GitHubAuthorizationSettings,
    GitHubConnectionAttempt,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class StartGitHubConnectionResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    authorization_url: str
    state: str
    pkce_verifier: SecretStr


class StartGitHubConnectionCommand(BaseModel, Command[StartGitHubConnectionResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.connection.connect", resource="source_control"
    )
    project_id: UUID
    now: datetime


@command_handler(StartGitHubConnectionCommand)
class StartGitHubConnectionHandler:
    def __init__(
        self,
        attempts: GitHubAuthorizationAttemptStore,
        principal: AuthenticatedPrincipal,
        settings: GitHubAuthorizationSettings,
    ) -> None:
        self._attempts = attempts
        self._principal = principal
        self._settings = settings

    async def execute(self, command: StartGitHubConnectionCommand) -> StartGitHubConnectionResult:
        if not all(
            (
                self._settings.github_app_slug,
                self._settings.github_callback_url,
                self._settings.github_client_id,
            )
        ):
            raise ValueError("GitHub App authorization is not configured")
        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        state = f"{command.project_id}.{secrets.token_urlsafe(32)}"
        attempt = GitHubConnectionAttempt(
            state_digest=hashlib.sha256(state.encode()).hexdigest(),
            project_id=command.project_id,
            user_id=self._principal.user_id,
            session_id=self._principal.session_id,
            pkce_challenge=challenge,
            status="install",
            expires_at=command.now.astimezone(UTC) + timedelta(minutes=10),
        )
        await self._attempts.add_connection_attempt(attempt)
        slug = quote(self._settings.github_app_slug or "", safe="")
        url = f"https://github.com/apps/{slug}/installations/new?{urlencode({'state': state})}"
        return StartGitHubConnectionResult(
            authorization_url=url, state=state, pkce_verifier=SecretStr(verifier)
        )
