"""Verify a GitHub App installation and advance the authorization attempt."""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import ClassVar
from urllib.parse import urlencode
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.source_control import (
    GitHubAuthorizationAttemptStore,
    GitHubAuthorizationSettings,
    GitHubInstallationAccount,
    GitHubInstallationProvider,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.authorization_attempts import (
    invalid_github_state,
    load_github_attempt,
)
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result


class VerifyGitHubInstallationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    authorization_url: str
    project_id: UUID


class VerifyGitHubInstallationCommand(BaseModel, Command[VerifyGitHubInstallationResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.connection.connect", resource="source_control"
    )
    project_id: UUID
    state: str
    installation_id: int
    now: datetime


@dataclass(frozen=True, slots=True)
class InstallationVerificationFailure:
    error: HubApplicationError
    retry_installation: bool = False


@command_handler(VerifyGitHubInstallationCommand, staged=True, persists_result=True)
class VerifyGitHubInstallationHandler:
    def __init__(
        self,
        attempts: GitHubAuthorizationAttemptStore,
        github: GitHubInstallationProvider,
        principal: AuthenticatedPrincipal,
        settings: GitHubAuthorizationSettings,
    ) -> None:
        self._attempts = attempts
        self._github = github
        self._principal = principal
        self._settings = settings

    async def prepare(
        self, command: VerifyGitHubInstallationCommand
    ) -> DeferredExecution[GitHubInstallationAccount | InstallationVerificationFailure]:
        attempt = await load_github_attempt(
            self._attempts,
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
        )
        if attempt.status != "install":
            raise invalid_github_state()
        await self._attempts.update_connection_attempt(
            replace(attempt, status="verifying_installation")
        )
        github = self._github
        installation_id = command.installation_id

        async def verify_installation() -> (
            GitHubInstallationAccount | InstallationVerificationFailure
        ):
            try:
                return await github.verify_installation(installation_id)
            except HubApplicationError as error:
                return InstallationVerificationFailure(
                    error, retry_installation=error.code == "provider_unavailable"
                )

        return verify_installation

    async def persist(
        self,
        command: VerifyGitHubInstallationCommand,
        provider_result: GitHubInstallationAccount | InstallationVerificationFailure,
    ) -> Result[VerifyGitHubInstallationResult]:
        attempt = await load_github_attempt(
            self._attempts,
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
        )
        if attempt.status != "verifying_installation":
            raise invalid_github_state()
        if isinstance(provider_result, InstallationVerificationFailure):
            if provider_result.retry_installation:
                await self._attempts.update_connection_attempt(replace(attempt, status="install"))
            else:
                await self._attempts.complete_connection_attempt(attempt.state_digest)
            return Result.fail(provider_result.error)
        if provider_result.installation_id != command.installation_id:
            await self._attempts.complete_connection_attempt(attempt.state_digest)
            return Result.fail(
                HubApplicationError(
                    "connector_credential_invalid",
                    "GitHub returned a different installation identity",
                    kind="invalid",
                )
            )
        if provider_result.suspended:
            await self._attempts.complete_connection_attempt(attempt.state_digest)
            return Result.fail(
                HubApplicationError(
                    "installation_suspended",
                    "GitHub App installation is suspended",
                    kind="unavailable",
                )
            )
        await self._attempts.update_connection_attempt(
            replace(
                attempt,
                status="authorize",
                installation_id=provider_result.installation_id,
                account_id=provider_result.account_id,
                account_login=provider_result.login,
            )
        )
        query = urlencode(
            {
                "client_id": self._settings.github_client_id,
                "redirect_uri": self._settings.github_callback_url,
                "state": command.state,
                "code_challenge": attempt.pkce_challenge,
                "code_challenge_method": "S256",
            }
        )
        return Result.ok(
            VerifyGitHubInstallationResult(
                authorization_url=f"https://github.com/login/oauth/authorize?{query}",
                project_id=command.project_id,
            )
        )
