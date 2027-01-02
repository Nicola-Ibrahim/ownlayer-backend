"""Small Identity Facade adapter for persistence-level integration tests."""

from typing import Any, cast

from backend_core.mediator import Command, Query
from backend_core.result import Result
from identity.application.interfaces.users import UserRepository
from identity.application.users.account_facts import (
    AccountProfilesResult,
    ActiveUserIdsResult,
    GetAccountProfilesHandler,
    GetAccountProfilesQuery,
    GetActiveUserIdsHandler,
    GetActiveUserIdsQuery,
    LockedUserIdsResult,
    LockUserIdsCommand,
    LockUserIdsHandler,
)


class IntegrationIdentityFacade:
    """Run the real account fact handlers over the test's current DB session."""

    def __init__(self, users: UserRepository) -> None:
        self._users = users

    async def query(self, query: Query[Any]) -> Result[Any]:
        if isinstance(query, GetActiveUserIdsQuery):
            value = await GetActiveUserIdsHandler(self._users).execute(query)
            return Result.ok(cast(ActiveUserIdsResult, value))
        if isinstance(query, GetAccountProfilesQuery):
            value = await GetAccountProfilesHandler(self._users).execute(query)
            return Result.ok(cast(AccountProfilesResult, value))
        raise AssertionError(f"unsupported test query: {type(query).__name__}")

    async def execute(self, command: Command[Any]) -> Result[Any]:
        if isinstance(command, LockUserIdsCommand):
            value = await LockUserIdsHandler(self._users).execute(command)
            return Result.ok(cast(LockedUserIdsResult, value))
        raise AssertionError(f"unsupported test command: {type(command).__name__}")
