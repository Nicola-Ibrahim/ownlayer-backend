"""Authoritative browser-session validation used only by the Identity Facade."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from identity.application.interfaces.security import TokenHasher
from identity.application.interfaces.session_tokens import SessionTokenVerifier
from identity.application.interfaces.sessions import (
    SessionAuthenticationState,
    SessionRepository,
)
from identity.domain.errors import SessionAuthenticationRejected


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    user_id: UUID
    session_id: UUID


async def authenticate_session(
    repository: SessionRepository,
    hasher: TokenHasher,
    session_token: str,
    user_id: UUID,
    session_id: UUID,
    *,
    csrf_required: bool = False,
    csrf_token: str | None = None,
    lock_for_mutation: bool = False,
) -> AuthenticatedPrincipal:
    state = await validate_session_state(
        repository,
        hasher,
        session_token,
        user_id,
        session_id,
        csrf_required=csrf_required,
        csrf_token=csrf_token,
        lock_for_mutation=lock_for_mutation,
    )
    touched = state.session.refresh(user=state.user, at=datetime.now(UTC))
    if touched is not state.session:
        await repository.save(touched)
    return AuthenticatedPrincipal(state.user.id, touched.id)


async def validate_session_state(
    repository: SessionRepository,
    hasher: TokenHasher,
    session_token: str,
    user_id: UUID,
    session_id: UUID,
    *,
    csrf_required: bool = False,
    csrf_token: str | None = None,
    lock_for_mutation: bool = False,
) -> SessionAuthenticationState:
    """Apply the shared read-only identity, expiry, and CSRF validation rules."""
    if csrf_required and csrf_token is None:
        raise SessionAuthenticationRejected()
    state = await repository.load_authentication_state(
        token_digest=hasher.digest(session_token),
        session_id=session_id,
        lock_for_mutation=lock_for_mutation,
    )
    if state is None:
        raise SessionAuthenticationRejected()
    # Loading may have waited on account/session locks. Capture time only after
    # those locks have been resolved so a session cannot pass an obsolete check.
    now = datetime.now(UTC)
    if state.user.id != user_id or state.session.id != session_id:
        raise SessionAuthenticationRejected()
    if csrf_required and (csrf_token is None or not hasher.matches(csrf_token, state.csrf_digest)):
        raise SessionAuthenticationRejected()
    state.session.require_valid(user=state.user, now=now)
    return state


async def resolve_signed_principal(
    session_token: str | None,
    verifier: SessionTokenVerifier,
    legacy_session_lookup: Callable[[UUID, str], Awaitable[UUID | None]],
) -> AuthenticatedPrincipal:
    """Verify signed identity and resolve legacy tokens outside Facades."""
    if session_token is None:
        raise SessionAuthenticationRejected()
    signed_identity = verifier.principal(session_token)
    if signed_identity is None:
        raise SessionAuthenticationRejected()
    user_id, session_id = signed_identity
    if session_id is None:
        session_id = await legacy_session_lookup(user_id, session_token)
    if session_id is None:
        raise SessionAuthenticationRejected()
    return AuthenticatedPrincipal(user_id, session_id)
