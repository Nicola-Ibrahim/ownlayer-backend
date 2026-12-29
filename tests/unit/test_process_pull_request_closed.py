import asyncio
from uuid import uuid4

from hub.application.environments.process_pull_request_closed import (
    ProcessPullRequestClosedCommand,
    ProcessPullRequestClosedHandler,
)


class CleanupScheduler:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, object]] = []

    async def schedule(self, message, *, available_at=None):
        self.calls.append(
            (
                message.payload["provider_repository_id"],
                message.payload["pull_request_number"],
                message.message_id,
            )
        )


def test_handler_records_verified_pull_request_cleanup_request():
    async def run() -> None:
        scheduler = CleanupScheduler()
        command = ProcessPullRequestClosedCommand(
            provider_repository_id="123456",
            pull_request_number=27,
            delivery_id=uuid4(),
        )

        result = await ProcessPullRequestClosedHandler(scheduler).execute(command)

        assert result.delivery_id == command.delivery_id
        assert scheduler.calls == [("123456", 27, command.delivery_id)]

    asyncio.run(run())
