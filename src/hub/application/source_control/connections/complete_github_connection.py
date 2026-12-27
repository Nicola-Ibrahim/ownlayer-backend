"""Complete user authorization for a previously verified GitHub installation."""

import base64
import hashlib
import hmac
from dataclasses import dataclass, replace
from datetime import datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.source_control import (
    GitHubAuthorizationAttemptStore,
    GitHubAuthorizedUser,
    GitHubOAuthProvider,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.authorization_attempts import (
    invalid_github_state,
    load_github_attempt,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result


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


@dataclass(frozen=True, slots=True)
class GitHubOAuthProviderFailure:
    error: HubApplicationError


type OAuthVerification = GitHubAuthorizedUser | GitHubOAuthProviderFailure | None


@command_handler(CompleteGitHubConnectionCommand, staged=True, persists_result=True)
class CompleteGitHubConnectionHandler:
    def __init__(
        self,
        attempts: GitHubAuthorizationAttemptStore,
        connections: SourceControlConnectionRepository,
        github: GitHubOAuthProvider,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._attempts = attempts
        self._connections = connections
        self._github = github
        self._principal = principal

    async def prepare(
        self, command: CompleteGitHubConnectionCommand
    ) -> DeferredExecution[OAuthVerification]:
        attempt = await load_github_attempt(
            self._attempts,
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
        await self._attempts.update_connection_attempt(replace(attempt, status="verifying_user"))
        github = self._github
        code = command.code
        verifier = command.verifier
        installation_id = attempt.installation_id

        async def verify_authorized_user() -> OAuthVerification:
            try:
                return await github.verify_authorized_installation(
                    code=code,
                    verifier=verifier,
                    installation_id=installation_id,
                )
            except HubApplicationError as error:
                return GitHubOAuthProviderFailure(error)

        return verify_authorized_user

    async def persist(
        self, command: CompleteGitHubConnectionCommand, provider_result: OAuthVerification
    ) -> Result[CompleteGitHubConnectionResult]:
        attempt = await load_github_attempt(
            self._attempts,
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
        )
        if attempt.status != "verifying_user":
            raise invalid_github_state()
        if isinstance(provider_result, GitHubOAuthProviderFailure):
            await self._attempts.complete_connection_attempt(attempt.state_digest)
            return Result.fail(provider_result.error)
        if provider_result is None:
            await self._attempts.complete_connection_attempt(attempt.state_digest)
            return Result.fail(
                HubApplicationError(
                    "github_installation_not_authorized",
                    "The GitHub user cannot access this installation",
                    kind="forbidden",
                )
            )
        if (
            attempt.installation_id is None
            or attempt.account_id is None
            or attempt.account_login is None
        ):
            await self._attempts.complete_connection_attempt(attempt.state_digest)
            return Result.fail(
                HubApplicationError(
                    "github_authorization_state_invalid",
                    "GitHub authorization expired or is invalid",
                    kind="invalid",
                )
            )
        integration = SourceControlConnection(
            id=uuid4(),
            project_id=attempt.project_id,
            provider=SourceControlProvider.GITHUB,
            account_login=attempt.account_login,
            connected_by=attempt.user_id,
            installation_id=attempt.installation_id,
            account_id=attempt.account_id,
            github_user_id=provider_result.user_id,
            github_user_login=provider_result.login,
        )
        existing = await self._connections.get_connection_by_account(
            project_id=attempt.project_id,
            provider=SourceControlProvider.GITHUB.value,
            account_id=attempt.account_id,
            account_login=attempt.account_login,
        )
        if existing is not None:
            if existing.connected:
                await self._attempts.complete_connection_attempt(attempt.state_digest)
                return Result.fail(
                    HubApplicationError(
                        "connector_conflict",
                        "This GitHub account is already connected",
                        kind="conflict",
                    )
                )
            integration = existing.reconnect(
                connected_by=attempt.user_id,
                installation_id=attempt.installation_id,
                account_id=attempt.account_id,
                account_login=attempt.account_login,
                github_user_id=provider_result.user_id,
                github_user_login=provider_result.login,
            )
        if not await self._connections.connect_source_control(
            integration=integration, now=command.now
        ):
            await self._attempts.complete_connection_attempt(attempt.state_digest)
            return Result.fail(
                HubApplicationError(
                    "connector_conflict",
                    "This GitHub installation is already connected",
                    kind="conflict",
                )
            )
        await self._attempts.complete_connection_attempt(attempt.state_digest)
        return Result.ok(CompleteGitHubConnectionResult(project_id=attempt.project_id))
