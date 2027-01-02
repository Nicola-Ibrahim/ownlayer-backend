"""Verify a GitHub App installation and advance the authorization attempt."""

from dataclasses import replace
from datetime import datetime
from typing import ClassVar
from urllib.parse import urlencode
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.source_control import (
    GitHubAuthorizationPersistence,
    GitHubAuthorizationProvider,
    GitHubAuthorizationSettings,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.authorization_attempts import (
    invalid_github_state,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal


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


@command_handler(VerifyGitHubInstallationCommand, external_io=True)
class VerifyGitHubInstallationHandler:
    def __init__(
        self,
        persistence: GitHubAuthorizationPersistence,
        github: GitHubAuthorizationProvider,
        principal: AuthenticatedPrincipal,
        settings: GitHubAuthorizationSettings,
    ) -> None:
        self._persistence = persistence
        self._github = github
        self._principal = principal
        self._settings = settings

    async def execute(
        self, command: VerifyGitHubInstallationCommand
    ) -> VerifyGitHubInstallationResult:
        attempt = await self._persistence.load_attempt(
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
        )
        if attempt.status != "install":
            raise invalid_github_state()
        attempt = await self._persistence.transition_attempt(
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
            expected_status="install",
            attempt=replace(attempt, status="verifying_installation"),
        )
        try:
            provider_result = await self._github.verify_installation(command.installation_id)
        except HubApplicationError as error:
            current = await self._persistence.load_attempt(
                self._principal,
                project_id=command.project_id,
                state=command.state,
                now=command.now,
            )
            if current.status != "verifying_installation":
                raise invalid_github_state() from error
            if error.code == "provider_unavailable":
                await self._persistence.transition_attempt(
                    self._principal,
                    project_id=command.project_id,
                    state=command.state,
                    now=command.now,
                    expected_status="verifying_installation",
                    attempt=replace(current, status="install"),
                )
            else:
                await self._persistence.complete_attempt(
                    self._principal,
                    project_id=command.project_id,
                    state=command.state,
                    now=command.now,
                    state_digest=current.state_digest,
                )
            raise

        attempt = await self._persistence.load_attempt(
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
        )
        if attempt.status != "verifying_installation":
            raise invalid_github_state()
        if provider_result.installation_id != command.installation_id:
            await self._persistence.complete_attempt(
                self._principal,
                project_id=command.project_id,
                state=command.state,
                now=command.now,
                state_digest=attempt.state_digest,
            )
            raise HubApplicationError(
                "connector_credential_invalid",
                "GitHub returned a different installation identity",
                kind="invalid",
            )
        if provider_result.suspended:
            await self._persistence.complete_attempt(
                self._principal,
                project_id=command.project_id,
                state=command.state,
                now=command.now,
                state_digest=attempt.state_digest,
            )
            raise HubApplicationError(
                "installation_suspended",
                "GitHub App installation is suspended",
                kind="unavailable",
            )
        await self._persistence.transition_attempt(
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
            expected_status="verifying_installation",
            attempt=replace(
                attempt,
                status="authorize",
                installation_id=provider_result.installation_id,
                account_id=provider_result.account_id,
                account_login=provider_result.login,
            ),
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
        return VerifyGitHubInstallationResult(
            authorization_url=f"https://github.com/login/oauth/authorize?{query}",
            project_id=command.project_id,
        )
