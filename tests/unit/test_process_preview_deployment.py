"""Preview deployment scheduling crosses the authenticated Backend boundary."""

import asyncio
from uuid import uuid4

import httpx
from pydantic import SecretStr

from ownlayer_contracts.delivery import PreviewDeploymentScheduleResult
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


def test_backend_preview_scheduler_authenticates_and_deserializes_response(monkeypatch):
    project_id, environment_id, build_id, deployment_id = (uuid4() for _ in range(4))
    expected = PreviewDeploymentScheduleResult(
        deployment_id=deployment_id,
        environment_id=environment_id,
        build_id=build_id,
        generation=2,
    )

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, *, json, headers):
            assert url == "https://backend.example.test/internal/delivery/previews/schedule"
            assert json == {
                "project_id": str(project_id),
                "environment_id": str(environment_id),
                "build_id": str(build_id),
            }
            assert headers["Authorization"] == "Bearer " + "t" * 32
            return httpx.Response(
                200,
                content=expected.model_dump_json(),
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr("worker.jobs.deployments.context.httpx.AsyncClient", lambda **_: Client())
    scheduler = BackendPreviewApplicationDeploymentExecution(
        "https://backend.example.test", SecretStr("t" * 32)
    )

    result = asyncio.run(
        scheduler.schedule(
            project_id=project_id,
            environment_id=environment_id,
            build_id=build_id,
        )
    )

    assert result == expected
