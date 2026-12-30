"""HTTP request models for session management."""

from uuid import UUID

from pydantic import AwareDatetime, Field

from api.core.schemas import Contract


class ChangePasswordRequest(Contract):
    current_password: str = Field(min_length=1, max_length=1024, repr=False)
    new_password: str = Field(min_length=12, max_length=1024, repr=False)


class SessionResponse(Contract):
    session_id: UUID
    created_at: AwareDatetime
    last_seen_at: AwareDatetime
    idle_expires_at: AwareDatetime
    absolute_expires_at: AwareDatetime
    current: bool


class SessionPageResponse(Contract):
    items: list[SessionResponse]
    next_cursor: str | None
