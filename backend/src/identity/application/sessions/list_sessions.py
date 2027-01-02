from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.sessions import SessionRepository


class SessionDetails(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    session_id: UUID
    created_at: datetime
    last_seen_at: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime
    current: bool


class ListSessionsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[SessionDetails, ...]


class ListSessionsQuery(BaseModel, Query[ListSessionsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.sessions.list"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    limit: int = 50
    before: tuple[datetime, UUID] | None = None
    current: bool | None = None


@query_handler(ListSessionsQuery)
class ListSessionsHandler:
    def __init__(self, repository: SessionRepository, principal: AuthenticatedPrincipal) -> None:
        self.repository = repository
        self.principal = principal

    async def execute(self, query: ListSessionsQuery) -> ListSessionsResult:
        sessions = await self.repository.list_sessions(
            user_id=self.principal.user_id,
            current_session_id=self.principal.session_id,
            now=datetime.now(UTC),
            limit=query.limit,
            before=query.before,
            current=query.current,
        )
        return ListSessionsResult(
            items=tuple(
                SessionDetails(
                    session_id=session.id,
                    created_at=session.created_at,
                    last_seen_at=session.last_seen_at,
                    idle_expires_at=session.expiry.idle_at,
                    absolute_expires_at=session.expiry.absolute_at,
                    current=session.id == self.principal.session_id,
                )
                for session in sessions
            )
        )
