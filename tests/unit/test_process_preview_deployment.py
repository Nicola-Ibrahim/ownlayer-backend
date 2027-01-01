"""Preview deployment requests are durably published by Worker."""

import asyncio
from uuid import uuid4

from ownlayer_contracts.worker_requests import PREVIEW_DEPLOYMENT_SCHEDULE_REQUEST_TOPIC
from worker.jobs.deployments.preview import (
    DeployPreviewJob,
    WorkerPreviewApplicationDeploymentExecution,
)


def test_preview_job_publishes_only_business_identifiers_as_durable_request() -> None:
    project_id, environment_id, build_id = (uuid4() for _ in range(3))

    class Requests:
        def __init__(self) -> None:
            self.messages = []

        async def publish(self, message) -> None:
            self.messages.append(message)

    requests = Requests()
    execution = WorkerPreviewApplicationDeploymentExecution(requests)  # type: ignore[arg-type]
    asyncio.run(
        DeployPreviewJob(execution).execute(
            project_id=project_id,
            environment_id=environment_id,
            build_id=build_id,
        )
    )

    assert len(requests.messages) == 1
    message = requests.messages[0]
    assert message.topic == PREVIEW_DEPLOYMENT_SCHEDULE_REQUEST_TOPIC
    payload = message.payload["request"]
    assert str(project_id) in payload
    assert str(environment_id) in payload
    assert str(build_id) in payload
