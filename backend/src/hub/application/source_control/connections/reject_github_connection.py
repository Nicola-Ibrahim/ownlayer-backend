"""Consume an explicitly rejected GitHub authorization attempt."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.source_control import GitHubAuthorizationAttemptStore
from hub.application.source_control.connections.authorization_attempts import (
    invalid_github_state,
    load_github_attempt,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class RejectGitHubConnectionResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    rejected: bool = True


class RejectGitHubConnectionCommand(BaseModel, Command[RejectGitHubConnectionResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.connection.connect", resource="source_control"
    )
    project_id: UUID
    state: str
    now: datetime


@command_handler(RejectGitHubConnectionCommand)
class RejectGitHubConnectionHandler:
    def __init__(
        self, attempts: GitHubAuthorizationAttemptStore, principal: AuthenticatedPrincipal
    ) -> None:
        self._attempts = attempts
        self._principal = principal

    async def execute(self, command: RejectGitHubConnectionCommand) -> RejectGitHubConnectionResult:
        attempt = await load_github_attempt(
            self._attempts,
            self._principal,
            project_id=command.project_id,
            state=command.state,
            now=command.now,
        )
        if attempt.status not in {"install", "authorize"}:
            raise invalid_github_state()
        await self._attempts.complete_connection_attempt(attempt.state_digest)
        return RejectGitHubConnectionResult(project_id=attempt.project_id)
