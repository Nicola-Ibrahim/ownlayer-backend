"""Identity-owned account and session facts exposed to trusted contexts."""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from identity.application.authentication.session_validation import (
    authenticate_session,
    validate_session_state,
)
from identity.application.interfaces.security import TokenHasher
from identity.application.interfaces.sessions import SessionRepository
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityAuthenticationRejected,
    IdentitySessionAuthority,
    IdentityUserDirectory,
    IdentityUserProfile,
)
from identity.domain.errors import SessionAuthenticationRejected
from identity.infra.persistence.models.user import UserRow
from shared.authorization.models import AuthorizationRequest
from shared.mediator import Command, Query


class SQLAlchemyIdentityUserDirectory(IdentityUserDirectory):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def active_user_ids(self, user_ids: tuple[UUID, ...]) -> frozenset[UUID]:
        if not user_ids:
            return frozenset()
        rows = await self._session.scalars(
            select(UserRow.id).where(UserRow.id.in_(user_ids), UserRow.is_active.is_(True))
        )
        return frozenset(rows)

    async def lock_user_ids(self, user_ids: tuple[UUID, ...]) -> frozenset[UUID]:
        if not user_ids:
            return frozenset()
        rows = await self._session.scalars(
            select(UserRow.id)
            .where(UserRow.id.in_(user_ids))
            .order_by(UserRow.id)
            .with_for_update()
        )
        return frozenset(rows)

    async def profiles(self, user_ids: tuple[UUID, ...]) -> tuple[IdentityUserProfile, ...]:
        if not user_ids:
            return ()
        rows = await self._session.execute(
            select(UserRow.id, UserRow.username, UserRow.display_name, UserRow.is_active).where(
                UserRow.id.in_(user_ids)
            )
        )
        return tuple(IdentityUserProfile(*row) for row in rows)


class SQLAlchemyIdentitySessionAuthority(IdentitySessionAuthority):
    def __init__(
        self,
        sessions: SessionRepository,
        hasher: TokenHasher,
    ) -> None:
        self._sessions = sessions
        self._hasher = hasher

    async def authenticate(
        self,
        principal: AuthenticatedPrincipal,
        session_token: str,
        *,
        csrf_token: str | None,
        csrf_required: bool,
        lock_for_mutation: bool,
    ) -> AuthenticatedPrincipal:
        try:
            return await authenticate_session(
                self._sessions,
                self._hasher,
                session_token,
                principal.user_id,
                principal.session_id,
                csrf_required=csrf_required,
                csrf_token=csrf_token,
                lock_for_mutation=lock_for_mutation,
            )
        except SessionAuthenticationRejected as error:
            raise IdentityAuthenticationRejected() from error

    async def authorization_facts(
        self,
        principal: AuthenticatedPrincipal,
        operation: Command[Any] | Query[Any],
    ) -> AuthorizationRequest:
        resource_kind = operation.authorization.resource or "identity"
        resource_id = principal.session_id
        owner_id: UUID | None = principal.user_id
        target_exists: bool | None = True
        if resource_kind == "session":
            requested_session_id = getattr(operation, "session_id", None)
            if isinstance(requested_session_id, UUID):
                resource_id = requested_session_id
            owner_id, target_exists = await self._sessions.session_authority(resource_id)
        return AuthorizationRequest(
            subject_id=principal.user_id,
            action=operation.authorization.action or "",
            resource_kind=resource_kind,
            resource_id=resource_id,
            owner_id=owner_id,
            target_exists=target_exists,
        )

    async def validate(
        self,
        principal: AuthenticatedPrincipal,
        session_token: str,
        *,
        csrf_token: str | None,
        csrf_required: bool,
        lock_for_mutation: bool,
    ) -> None:
        try:
            await validate_session_state(
                self._sessions,
                self._hasher,
                session_token,
                principal.user_id,
                principal.session_id,
                csrf_required=csrf_required,
                csrf_token=csrf_token,
                lock_for_mutation=lock_for_mutation,
            )
        except SessionAuthenticationRejected as error:
            raise IdentityAuthenticationRejected() from error
