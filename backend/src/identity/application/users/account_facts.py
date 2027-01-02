"""Identity account facts requested by the Hub through its Facade."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import (
    AuthorizationMetadata,
    Command,
    Query,
    command_handler,
    query_handler,
)
from identity.application.interfaces.users import UserRepository


class ActiveUserIdsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_ids: tuple[UUID, ...]


class GetActiveUserIdsQuery(BaseModel, Query[ActiveUserIdsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.accounts.active_ids", resource="account", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_ids: tuple[UUID, ...]


@query_handler(GetActiveUserIdsQuery)
class GetActiveUserIdsHandler:
    def __init__(self, users: UserRepository) -> None:
        self._users = users

    async def execute(self, query: GetActiveUserIdsQuery) -> ActiveUserIdsResult:
        return ActiveUserIdsResult(
            user_ids=tuple(sorted(await self._users.active_user_ids(query.user_ids)))
        )


class LockedUserIdsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_ids: tuple[UUID, ...]


class LockUserIdsCommand(BaseModel, Command[LockedUserIdsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.accounts.lock_ids", resource="account", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_ids: tuple[UUID, ...]


@command_handler(LockUserIdsCommand)
class LockUserIdsHandler:
    def __init__(self, users: UserRepository) -> None:
        self._users = users

    async def execute(self, command: LockUserIdsCommand) -> LockedUserIdsResult:
        return LockedUserIdsResult(
            user_ids=tuple(sorted(await self._users.lock_user_ids(command.user_ids)))
        )


class AccountProfile(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    username: str
    display_name: str | None
    active: bool


class AccountProfilesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    profiles: tuple[AccountProfile, ...]


class GetAccountProfilesQuery(BaseModel, Query[AccountProfilesResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.accounts.profiles", resource="account", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_ids: tuple[UUID, ...]


@query_handler(GetAccountProfilesQuery)
class GetAccountProfilesHandler:
    def __init__(self, users: UserRepository) -> None:
        self._users = users

    async def execute(self, query: GetAccountProfilesQuery) -> AccountProfilesResult:
        return AccountProfilesResult(
            profiles=tuple(
                AccountProfile(
                    user_id=profile.user_id,
                    username=profile.username,
                    display_name=profile.display_name,
                    active=profile.active,
                )
                for profile in await self._users.profiles(query.user_ids)
            )
        )
