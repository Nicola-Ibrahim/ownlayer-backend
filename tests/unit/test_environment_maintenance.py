import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from hub.application.environments.maintenance import (
    CleanupPullRequestPreviewsHandler,
    ExpireEnvironmentInstancesHandler,
    PreviewCleanupCandidate,
    SweepClosedPullRequestPreviewsHandler,
)
from hub.application.interfaces.source_control import GitHubInstallation


def test_expiry_handler_delegates_each_scoped_cleanup_to_the_application_use_case() -> None:
    async def run() -> None:
        now = datetime(2026, 12, 20, tzinfo=UTC)
        first = (uuid4(), uuid4())
        second = (uuid4(), uuid4())
        environments = AsyncMock()
        environments.expired.return_value = (first, second)
        delete = AsyncMock()
        handler = ExpireEnvironmentInstancesHandler(environments, delete)

        result = await handler.execute(now=now, limit=10)

        assert result.requested == 2
        assert result.skipped == 0
        environments.expired.assert_awaited_once_with(now=now, limit=10)
        assert [call.args[0].project_id for call in delete.execute.await_args_list] == [
            first[0],
            second[0],
        ]

    asyncio.run(run())


def test_closed_pull_request_cleanup_is_scoped_by_connected_repository_and_instance() -> None:
    async def run() -> None:
        repository = SimpleNamespace(id=uuid4())
        instance = SimpleNamespace(project_id=uuid4(), id=uuid4())
        repositories = AsyncMock()
        repositories.find_repositories_by_provider_id.return_value = (repository,)
        environments = AsyncMock()
        environments.preview_instances_for_pull_request.return_value = (instance,)
        delete = AsyncMock()
        handler = CleanupPullRequestPreviewsHandler(repositories, environments, delete)

        result = await handler.execute(provider_repository_id="123456", pull_request_number=9)

        assert result.requested == 1
        assert result.skipped == 0
        repositories.find_repositories_by_provider_id.assert_awaited_once_with(
            provider_repository_id="123456"
        )
        environments.preview_instances_for_pull_request.assert_awaited_once_with(
            repository_id=repository.id,
            pull_request_number=9,
        )
        delete.execute.assert_awaited_once()
        command = delete.execute.await_args.args[0]
        assert command.project_id == instance.project_id
        assert command.instance_id == instance.id

    asyncio.run(run())


def test_sweep_checks_provider_before_requesting_cleanup() -> None:
    async def run() -> None:
        candidate = PreviewCleanupCandidate(
            environment_id=uuid4(),
            project_id=uuid4(),
            pull_request_number=12,
            installation=GitHubInstallation(44),
            repository_slug="org/repo",
        )

        class Execution:
            def __init__(self) -> None:
                self.pages = 0
                self.deleted = []

            async def list_candidates(self, *, after, limit):
                self.pages += 1
                if self.pages == 1:
                    return (candidate,)
                assert after == candidate.environment_id
                return ()

            async def request_cleanup(self, *, project_id, environment_id):
                self.deleted.append((project_id, environment_id))

        class GitHub:
            async def get_pull_request(self, installation, repository, number):
                assert installation == candidate.installation
                assert repository == candidate.repository_slug
                assert number == candidate.pull_request_number
                return SimpleNamespace(state="closed")

        execution = Execution()
        result = await SweepClosedPullRequestPreviewsHandler(execution, GitHub()).execute()

        assert result.requested == 1
        assert execution.deleted == [(candidate.project_id, candidate.environment_id)]

    asyncio.run(run())
