import asyncio
from datetime import timedelta
from uuid import uuid4

from ownlayer_contracts.resources import (
    resource_operation,
)
from worker.jobs.resources.recovery import RecoverResourceOperationsJob


def test_resource_recovery_rearms_deterministic_message_for_current_attempt() -> None:
    operation_id = uuid4()

    class Queue:
        async def recoverable_operation_ids(self):
            return ((operation_id, 3),)

    class Outbox:
        messages = ()

        async def rearm(self, messages, *, cooldown):
            self.messages = messages
            assert cooldown == timedelta(seconds=30)
            return len(messages)

    outbox = Outbox()
    handler = RecoverResourceOperationsJob(Queue(), outbox)

    count = asyncio.run(handler.execute(cooldown=timedelta(seconds=30)))

    assert count == 1
    assert len(outbox.messages) == 1
    assert outbox.messages[0].payload == {"operation_id": str(operation_id)}
    assert outbox.messages[0].message_id == resource_operation(operation_id, 3).message_id
