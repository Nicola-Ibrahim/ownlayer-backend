"""Preview deployment scheduling crosses the authenticated Backend boundary."""

import asyncio
import json
from uuid import uuid4

import httpx
from pydantic import SecretStr

from ownlayer_contracts.delivery import PreviewDeploymentScheduleResult
from worker.backend_client import BackendClient
from worker.jobs.deployments.context import BackendPreviewApplicationDeploymentExecution
from worker.jobs.deployments.preview import DeployPreviewJob


def test_preview_job_forwards_only_business_identifiers_to_backend():
    project_id, environment_id, build_id = uuid4(), uuid4(), uuid4()
    expected = PreviewDeploymentScheduleResult(
        deployment_id=uuid4(),
        environment_id=environment_id,
        build_id=build_id,
        generation=1,
    )

    class Scheduler:
        def __init__(self) -> None:
            self.arguments = None

        async def schedule(self, *, project_id, environment_id, build_id):
            self.arguments = (project_id, environment_id, build_id)
            return expected

    scheduler = Scheduler()
    result = asyncio.run(
        DeployPreviewJob(scheduler).execute(
            project_id=project_id,
            environment_id=environment_id,
            build_id=build_id,
        )
    )

    assert result == expected
    assert scheduler.arguments == (project_id, environment_id, build_id)


def test_backend_preview_scheduler_authenticates_and_deserializes_response():
    project_id, environment_id, build_id, deployment_id = (uuid4() for _ in range(4))
    expected = PreviewDeploymentScheduleResult(
        deployment_id=deployment_id,
        environment_id=environment_id,
        build_id=build_id,
        generation=2,
    )

    def respond(request):
        assert request.url == httpx.URL(
            "https://backend.example.test/internal/delivery/previews/schedule"
        )
        assert json.loads(request.content) == {
            "project_id": str(project_id),
            "environment_id": str(environment_id),
            "build_id": str(build_id),
        }
        assert request.headers["Authorization"] == "Bearer " + "t" * 32
        return httpx.Response(200, content=expected.model_dump_json())

    client = BackendClient(
        "https://backend.example.test", SecretStr("t" * 32), transport=httpx.MockTransport(respond)
    )
    scheduler = BackendPreviewApplicationDeploymentExecution(client)

    result = asyncio.run(
        scheduler.schedule(
            project_id=project_id,
            environment_id=environment_id,
            build_id=build_id,
        )
    )

    assert result == expected
    asyncio.run(client.aclose())
