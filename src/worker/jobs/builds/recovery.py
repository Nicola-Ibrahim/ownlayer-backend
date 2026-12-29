"""Repair durable build and customer-workflow wake-ups."""

from datetime import timedelta

from hub.messages.delivery import cancel_workflow_image_build, image_build, workflow_image_build
from worker.jobs.builds.contracts import ImageBuildExecutionQueue
from worker.jobs.outbox_contracts import OutboxRecovery


class RecoverImageBuildExecutionsJob:
    def __init__(self, queue: ImageBuildExecutionQueue, outbox: OutboxRecovery) -> None:
        self._queue = queue
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        recoverable = await self._queue.recoverable_builds()
        external = await self._queue.recoverable_external_builds()
        cancellations = await self._queue.recoverable_external_cancellations()
        messages = (
            tuple(image_build(build_id, generation) for build_id, generation in recoverable)
            + tuple(workflow_image_build(build_id, generation) for build_id, generation in external)
            + tuple(
                cancel_workflow_image_build(build_id, generation)
                for build_id, generation in cancellations
            )
        )
        return await self._outbox.rearm(messages, cooldown=cooldown)
