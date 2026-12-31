import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from hub.application.interfaces.source_control import GitHubInstallation
from worker.jobs.deployments.maintenance import (
    CleanupPullRequestPreviewsJob,
    EnvironmentCleanupCandidate,
    ExpireEnvironmentInstancesJob,
    PreviewCleanupCandidate,
    SweepClosedPullRequestPreviewsJob,
)


def test_expiry_job_requests_backend_expiration() -> None:
    async def run() -> None:
        requester = SimpleNamespace(expire=AsyncMock())
        handler = ExpireEnvironmentInstancesJob(requester)
        assert await handler.execute() is None
        requester.expire.assert_awaited_once_with()

    asyncio.run(run())


def test_closed_pull_request_cleanup_uses_backend_boundary() -> None:
    async def run() -> None:
        instance = EnvironmentCleanupCandidate(environment_id=uuid4(), project_id=uuid4())
        execution = SimpleNamespace(
            pull_request_preview_instances=AsyncMock(return_value=(instance,))
        )
        cleanup = SimpleNamespace(request_cleanup=AsyncMock())
        handler = CleanupPullRequestPreviewsJob(execution, cleanup)

        result = await handler.execute(provider_repository_id="123456", pull_request_number=9)

        assert result.requested == 1
        assert result.skipped == 0
        cleanup.request_cleanup.assert_awaited_once_with(
            project_id=instance.project_id,
            environment_id=instance.environment_id,
        )

    asyncio.run(run())


def test_sweep_checks_provider_before_backend_cleanup_request() -> None:
    async def run() -> None:
        candidate = PreviewCleanupCandidate(
            environment_id=uuid4(),
            project_id=uuid4(),
            pull_request_number=12,
            installation=GitHubInstallation(44),
            repository_slug="org/repo",
        )
        events: list[str] = []

        class Execution:
            def __init__(self) -> None:
                self.pages = 0

            async def list_candidates(self, *, after, limit):
                self.pages += 1
                events.append("list_candidates")
                if self.pages == 1:
                    return (candidate,)
                assert after == candidate.environment_id
                return ()

        class Cleanup:
            async def request_cleanup(self, *, project_id, environment_id):
                events.append("request_cleanup")
                assert (project_id, environment_id) == (
                    candidate.project_id,
                    candidate.environment_id,
                )

            async def expire(self):
                raise AssertionError("Expiry is not part of this test")

        class GitHub:
            async def get_pull_request(self, installation, repository, number):
                events.append("github")
                assert installation == candidate.installation
                assert repository == candidate.repository_slug
                assert number == candidate.pull_request_number
                return SimpleNamespace(state="closed")

        result = await SweepClosedPullRequestPreviewsJob(Execution(), Cleanup(), GitHub()).execute()

        assert result.requested == 1
        assert events == ["list_candidates", "github", "request_cleanup", "list_candidates"]

    asyncio.run(run())
