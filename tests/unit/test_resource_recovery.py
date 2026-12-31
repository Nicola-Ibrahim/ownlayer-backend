import asyncio

from worker.jobs.resources.recovery import RecoverResourceOperationsJob


def test_resource_recovery_rearms_deterministic_message_for_current_attempt() -> None:
    class Queue:
        async def recover_due(self):
            return 3

    handler = RecoverResourceOperationsJob(Queue())
    assert asyncio.run(handler.execute()) == 3
