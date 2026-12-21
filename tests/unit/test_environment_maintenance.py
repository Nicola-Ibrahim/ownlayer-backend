import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from hub.application.environments.maintenance import (
    CleanupPullRequestPreviewsHandler,
    EnvironmentCleanupCandidate,
    ExpireEnvironmentInstancesHandler,
    PreviewCleanupCandidate,
    SweepClosedPullRequestPreviewsHandler,
)
from hub.application.interfaces.source_control import GitHubInstallation
from hub.infra.persistence.execution import environments as cleanup_persistence
from hub.infra.persistence.execution.environments import SQLAlchemyPreviewCleanupExecution


def test_expiry_handler_delegates_each_scoped_cleanup_to_the_application_use_case() -> None:
    async def run() -> None:
        now = datetime(2026, 12, 20, tzinfo=UTC)
        first = (uuid4(), uuid4())
        second = (uuid4(), uuid4())
        execution = AsyncMock()
        execution.expired_instances.return_value = (first, second)
        handler = ExpireEnvironmentInstancesHandler(execution)

        result = await handler.execute(now=now, limit=10)

        assert result.requested == 2
        assert result.skipped == 0
        execution.expired_instances.assert_awaited_once_with(now=now, limit=10)
        assert [
            call.kwargs["project_id"] for call in execution.request_cleanup.await_args_list
        ] == [
            first[0],
            second[0],
        ]
        assert [
            call.kwargs["environment_id"] for call in execution.request_cleanup.await_args_list
        ] == [
            first[1],
            second[1],
        ]

    asyncio.run(run())


def test_closed_pull_request_cleanup_is_scoped_by_connected_repository_and_instance() -> None:
    async def run() -> None:
        instance = EnvironmentCleanupCandidate(environment_id=uuid4(), project_id=uuid4())
        execution = AsyncMock()
        execution.pull_request_preview_instances.return_value = (instance,)
        handler = CleanupPullRequestPreviewsHandler(execution)

        result = await handler.execute(provider_repository_id="123456", pull_request_number=9)

        assert result.requested == 1
        assert result.skipped == 0
        execution.pull_request_preview_instances.assert_awaited_once_with(
            provider_repository_id="123456",
            pull_request_number=9,
        )
        execution.request_cleanup.assert_awaited_once_with(
            project_id=instance.project_id,
            environment_id=instance.environment_id,
        )

    asyncio.run(run())


def test_expiry_cleanup_commits_prior_environments_when_a_later_cleanup_fails() -> None:
    async def run() -> None:
        first = (uuid4(), uuid4())
        second = (uuid4(), uuid4())
        third = (uuid4(), uuid4())
        committed: list[tuple[object, object]] = []

        class Execution:
            async def expired_instances(self, *, now, limit):
                return first, second, third

            async def request_cleanup(self, *, project_id, environment_id):
                if environment_id == second[1]:
                    raise RuntimeError("write failed")
                committed.append((project_id, environment_id))

        handler = ExpireEnvironmentInstancesHandler(Execution())
        try:
            await handler.execute()
        except RuntimeError as error:
            assert str(error) == "write failed"
        else:
            raise AssertionError("Expected the failed environment cleanup to propagate")

        assert committed == [first]

    asyncio.run(run())


def test_cleanup_execution_uses_one_transaction_per_environment_and_rolls_back_outbox_together(
    monkeypatch,
) -> None:
    first_environment = uuid4()
    failing_environment = uuid4()
    committed: list[tuple[object, object]] = []
    sessions = []

    class Transaction:
        def __init__(self, session):
            self.session = session

        async def __aenter__(self):
            self.session.pending = []
            return self

        async def __aexit__(self, error_type, error, traceback):
            if error_type is None:
                committed.extend(self.session.pending)
            self.session.pending.clear()

    class Session:
        def __init__(self):
            self.pending = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, error_type, error, traceback):
            return None

        def begin(self):
            return Transaction(self)

    class Sessions:
        def __call__(self):
            session = Session()
            sessions.append(session)
            return session

    class Repository:
        def __init__(self, session):
            self.session = session

    class DeletionHandler:
        def __init__(self, *, environments, builds, resources, deployments, outbox):
            self.session = environments.session
            assert all(
                repository.session is self.session
                for repository in (builds, resources, deployments, outbox)
            )

        async def execute(self, command):
            self.session.pending.append(("domain", command.instance_id))
            self.session.pending.append(("outbox", command.instance_id))
            if command.instance_id == failing_environment:
                raise RuntimeError("write failed")

    monkeypatch.setattr(cleanup_persistence, "SQLAlchemyEnvironmentInstanceRepository", Repository)
    monkeypatch.setattr(cleanup_persistence, "SQLAlchemyBuildRepository", Repository)
    monkeypatch.setattr(cleanup_persistence, "SQLAlchemyResourceRepository", Repository)
    monkeypatch.setattr(cleanup_persistence, "SQLAlchemyDeploymentRepository", Repository)
    monkeypatch.setattr(cleanup_persistence, "SQLAlchemyTransactionalOutbox", Repository)
    monkeypatch.setattr(cleanup_persistence, "DeleteEnvironmentInstanceHandler", DeletionHandler)

    async def run() -> None:
        execution = SQLAlchemyPreviewCleanupExecution(Sessions())
        await execution.request_cleanup(project_id=uuid4(), environment_id=first_environment)
        try:
            await execution.request_cleanup(project_id=uuid4(), environment_id=failing_environment)
        except RuntimeError as error:
            assert str(error) == "write failed"
        else:
            raise AssertionError("Expected the failing cleanup transaction to roll back")

    asyncio.run(run())
    assert len(sessions) == 2
    assert committed == [
        ("domain", first_environment),
        ("outbox", first_environment),
    ]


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
                self.events = []

            async def list_candidates(self, *, after, limit):
                self.pages += 1
                self.events.append("list_candidates")
                if self.pages == 1:
                    return (candidate,)
                assert after == candidate.environment_id
                return ()

            async def request_cleanup(self, *, project_id, environment_id):
                self.deleted.append((project_id, environment_id))
                self.events.append("request_cleanup")

        class GitHub:
            async def get_pull_request(self, installation, repository, number):
                execution.events.append("github")
                assert installation == candidate.installation
                assert repository == candidate.repository_slug
                assert number == candidate.pull_request_number
                return SimpleNamespace(state="closed")

        execution = Execution()
        result = await SweepClosedPullRequestPreviewsHandler(execution, GitHub()).execute()

        assert result.requested == 1
        assert execution.deleted == [(candidate.project_id, candidate.environment_id)]
        assert execution.events == [
            "list_candidates",
            "github",
            "request_cleanup",
            "list_candidates",
        ]

    asyncio.run(run())
