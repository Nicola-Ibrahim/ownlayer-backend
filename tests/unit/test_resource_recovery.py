import asyncio
from datetime import timedelta
from uuid import uuid4

from worker.application.provisioning.recovery import RecoverResourceOperationsHandler


def test_resource_recovery_rearms_deterministic_message_for_current_attempt() -> None:
    operation_id = uuid4()

    class Queue:
        async def recoverable_operation_ids(self):
            return ((operation_id, 3),)

    class Outbox:
        messages = ()

        async def rearm(self, messages, *, now, cooldown):
            self.messages = messages
            assert cooldown == timedelta(seconds=30)
            return len(messages)

    outbox = Outbox()
    handler = RecoverResourceOperationsHandler(Queue(), outbox)

    count = asyncio.run(handler.execute(cooldown=timedelta(seconds=30)))

    assert count == 1
    assert len(outbox.messages) == 1
    assert outbox.messages[0].operation_id == operation_id
    assert outbox.messages[0].attempt == 3
    assert outbox.messages[0].message_id is not None
