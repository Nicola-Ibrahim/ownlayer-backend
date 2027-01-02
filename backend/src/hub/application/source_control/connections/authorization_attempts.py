"""Shared validation for browser-bound GitHub authorization attempts."""

import hashlib
from datetime import UTC, datetime
from uuid import UUID

from hub.application.interfaces.source_control import (
    GitHubAuthorizationAttemptStore,
    GitHubConnectionAttempt,
)
from hub.application.shared.errors import HubApplicationError
from identity.application.authentication.session_validation import AuthenticatedPrincipal


async def load_github_attempt(
    attempts: GitHubAuthorizationAttemptStore,
    principal: AuthenticatedPrincipal,
    *,
    project_id: UUID,
    state: str,
    now: datetime,
) -> GitHubConnectionAttempt:
    digest = hashlib.sha256(state.encode()).hexdigest()
    attempt = await attempts.get_connection_attempt(digest)
    if (
        attempt is None
        or attempt.expires_at <= now.astimezone(UTC)
        or attempt.project_id != project_id
        or attempt.user_id != principal.user_id
        or attempt.session_id != principal.session_id
    ):
        raise invalid_github_state()
    return attempt


def invalid_github_state() -> HubApplicationError:
    return HubApplicationError(
        "github_authorization_state_invalid",
        "GitHub authorization expired or is invalid",
        kind="invalid",
    )
