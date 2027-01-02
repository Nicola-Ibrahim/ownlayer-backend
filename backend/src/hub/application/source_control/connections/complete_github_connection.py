"""Complete user authorization for a previously verified GitHub installation."""

import base64
import hashlib
import hmac
from dataclasses import replace
from datetime import datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.source_control import (
    GitHubAuthorizationPersistence,
    GitHubAuthorizationProvider,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.authorization_attempts import invalid_github_state
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class CompleteGitHubConnectionResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    connected: bool = True


class CompleteGitHubConnectionCommand(BaseModel, Command[CompleteGitHubConnectionResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.connection.connect", resource="source_control"
    )
    project_id: UUID
    state: str
    code: str
    verifier: str
    now: datetime


@command_handler(CompleteGitHubConnectionCommand, external_io=True)
class CompleteGitHubConnectionHandler:
    def __init__(
        self,
        persistence: GitHubAuthorizationPersistence,
        github: GitHubAuthorizationProvider,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._persistence = persistence
        self._github = github
        self._principal = principal

    async def execute(
        self, command: CompleteGitHubConnectionCommand
    ) -> CompleteGitHubConnectionResult:
        attempt = await self._persistence.load_attempt(
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
        )
        if attempt.status != "authorize" or attempt.installation_id is None:
            raise invalid_github_state()
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(command.verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        if not hmac.compare_digest(challenge, attempt.pkce_challenge):
            raise invalid_github_state()
        await self._persistence.transition_attempt(
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
            expected_status="authorize",
            attempt=replace(attempt, status="verifying_user"),
        )
        try:
            provider_result = await self._github.verify_authorized_installation(
                code=command.code,
                verifier=command.verifier,
                installation_id=attempt.installation_id,
            )
        except HubApplicationError:
            await self._persistence.complete_attempt(
                self._principal,
                project_id=command.project_id,
                state=command.state,
                now=command.now,
                state_digest=attempt.state_digest,
            )
            raise
        current = await self._persistence.load_attempt(
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
        )
        if current.status != "verifying_user":
            raise invalid_github_state()
        if provider_result is None:
            await self._persistence.complete_attempt(
                self._principal,
                project_id=command.project_id,
                state=command.state,
                now=command.now,
                state_digest=current.state_digest,
            )
            raise HubApplicationError(
                "github_installation_not_authorized",
                "The GitHub user cannot access this installation",
                kind="forbidden",
            )
        if (
            current.installation_id is None
            or current.account_id is None
            or current.account_login is None
        ):
            await self._persistence.complete_attempt(
                self._principal,
                project_id=command.project_id,
                state=command.state,
                now=command.now,
                state_digest=current.state_digest,
            )
            raise HubApplicationError(
                "github_authorization_state_invalid",
                "GitHub authorization expired or is invalid",
                kind="invalid",
            )
        integration = SourceControlConnection(
            id=uuid4(),
            project_id=current.project_id,
            provider=SourceControlProvider.GITHUB,
            account_login=current.account_login,
            connected_by=current.user_id,
            installation_id=current.installation_id,
            account_id=current.account_id,
            github_user_id=provider_result.user_id,
            github_user_login=provider_result.login,
        )
        existing = await self._persistence.get_connection_by_account(
            project_id=current.project_id,
            provider=SourceControlProvider.GITHUB.value,
            account_id=current.account_id,
            account_login=current.account_login,
        )
        if existing is not None:
            if existing.connected:
                await self._persistence.complete_attempt(
                    self._principal,
                    project_id=command.project_id,
                    state=command.state,
                    now=command.now,
                    state_digest=current.state_digest,
                )
                raise HubApplicationError(
                    "connector_conflict",
                    "This GitHub account is already connected",
                    kind="conflict",
                )
            integration = existing.reconnect(
                connected_by=current.user_id,
                installation_id=current.installation_id,
                account_id=current.account_id,
                account_login=current.account_login,
                github_user_id=provider_result.user_id,
                github_user_login=provider_result.login,
            )
        if not await self._persistence.persist_authorized_connection(
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
            integration=integration,
        ):
            raise HubApplicationError(
                "connector_conflict",
                "This GitHub installation is already connected",
                kind="conflict",
            )
        return CompleteGitHubConnectionResult(project_id=current.project_id)
