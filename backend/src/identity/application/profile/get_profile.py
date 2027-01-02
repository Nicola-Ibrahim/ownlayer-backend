from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.users import UserRepository
from identity.domain.errors import SessionAuthenticationRejected


class GetProfileResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    username: str
    display_name: str | None


class GetProfileQuery(BaseModel, Query[GetProfileResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.profile.get"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


@query_handler(GetProfileQuery)
class GetProfileHandler:
    def __init__(self, users: UserRepository, principal: AuthenticatedPrincipal) -> None:
        self.users = users
        self.principal = principal

    async def execute(self, query: GetProfileQuery) -> GetProfileResult:
        profile = await self.users.get_profile(self.principal.user_id)
        if profile is None:
            raise SessionAuthenticationRejected()
        username, display_name = profile
        return GetProfileResult(
            user_id=self.principal.user_id,
            username=username,
            display_name=display_name,
        )
