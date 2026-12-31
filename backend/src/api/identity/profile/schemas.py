from uuid import UUID

from pydantic import Field

from api.core.schemas import Contract


class ProfileResponse(Contract):
    user_id: UUID
    username: str
    display_name: str | None


class UpdateProfileRequest(Contract):
    display_name: str | None = Field(max_length=100)
