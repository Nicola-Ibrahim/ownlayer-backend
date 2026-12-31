"""Session persistence contract and authentication read projection."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from identity.domain.session.session import Session
from identity.domain.user.user import User


@dataclass(frozen=True, slots=True)
class SessionAuthenticationState:
    session: Session
    user: User
    csrf_digest: str = field(repr=False)


class SessionRepository(ABC):
    @abstractmethod
    async def session_authority(self, session_id: UUID) -> tuple[UUID | None, bool]: ...

    @abstractmethod
    async def session_id_for_token(self, token_digest: str, user_id: UUID) -> UUID | None: ...

    @abstractmethod
    async def get_for_update(self, user_id: UUID, session_id: UUID) -> Session | None: ...

    @abstractmethod
    async def add(self, session: Session, *, token_digest: str, csrf_digest: str) -> None: ...

    @abstractmethod
    async def save(self, session: Session) -> None: ...

    @abstractmethod
    async def load_authentication_state(
        self,
        *,
        token_digest: str,
        session_id: UUID,
        lock_for_mutation: bool = False,
    ) -> SessionAuthenticationState | None: ...

    @abstractmethod
    async def update_csrf_digest(self, session_id: UUID, csrf_digest: str) -> None: ...

    @abstractmethod
    async def revoke_all(self, user_id: UUID, now: datetime) -> int: ...

    @abstractmethod
    async def list_sessions(
        self,
        user_id: UUID,
        current_session_id: UUID,
        now: datetime,
        *,
        limit: int = 50,
        before: tuple[datetime, UUID] | None = None,
        current: bool | None = None,
    ) -> tuple[Session, ...]: ...
