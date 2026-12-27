import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from hub.application.delivery.builds.get_build import GetBuildHandler, GetBuildQuery
from hub.application.delivery.builds.get_build_logs import GetBuildLogsHandler, GetBuildLogsQuery
from hub.application.delivery.builds.list_builds import ListBuildsHandler, ListBuildsQuery
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.build import Build, BuildStatus
from hub.domain.delivery.source_revision import SourceRevision


class BuildReaderFake:
    def __init__(self, builds: tuple[Build, ...]) -> None:
        self.builds = builds
        self.list_request = None
        self.log_request = None
        self.logs = "build step output"

    async def get(self, *, project_id, repository_id, build_id):
        return next(
            (
                build
                for build in self.builds
                if build.project_id == project_id
                and build.repository_id == repository_id
                and build.id == build_id
            ),
            None,
        )

    async def get_in_project(self, *, project_id, build_id):
        return next(
            (
                build
                for build in self.builds
                if build.project_id == project_id and build.id == build_id
            ),
            None,
        )

    async def list(self, *, project_id, repository_id, after, limit):
        self.list_request = (project_id, repository_id, after, limit)
        return tuple(
            build
            for build in self.builds
            if build.project_id == project_id and build.repository_id == repository_id
        )[:limit]

    async def get_logs(self, *, project_id, repository_id, build_id):
        self.log_request = (project_id, repository_id, build_id)
        if (
            await self.get(project_id=project_id, repository_id=repository_id, build_id=build_id)
            is None
        ):
            return None
        return self.logs


def build(*, project_id=None, repository_id=None) -> Build:
    now = datetime.now(UTC)
    return Build(
        id=uuid4(),
        project_id=project_id or uuid4(),
        repository_id=repository_id or uuid4(),
        target_id="isolated-builder",
        source_revision=SourceRevision("a" * 40),
        configuration_digest="b" * 64,
        architecture="linux_amd64",
        status=BuildStatus.QUEUED,
        generation=1,
        version=0,
        attempts=0,
        created_at=now,
    )


def test_get_build_is_scoped_to_project_and_build():
    project_id, repository_id = uuid4(), uuid4()
    accepted = build(project_id=project_id, repository_id=repository_id)
    reader = BuildReaderFake((accepted,))
    handler = GetBuildHandler(reader)

    result = asyncio.run(
        handler.execute(
            GetBuildQuery(
                project_id=project_id,
                build_id=accepted.id,
            )
        )
    )

    assert result.id == accepted.id
    assert result.status is BuildStatus.QUEUED
    assert result.artifact_digest is None


def test_get_build_does_not_expose_a_build_under_another_project():
    project_id = uuid4()
    accepted = build(project_id=project_id, repository_id=uuid4())
    handler = GetBuildHandler(BuildReaderFake((accepted,)))

    with pytest.raises(HubApplicationError, match="Build was not found"):
        asyncio.run(handler.execute(GetBuildQuery(project_id=uuid4(), build_id=accepted.id)))


def test_list_builds_uses_project_repository_and_bounded_limit():
    project_id, repository_id = uuid4(), uuid4()
    accepted = build(project_id=project_id, repository_id=repository_id)
    reader = BuildReaderFake((accepted, build()))

    result = asyncio.run(
        ListBuildsHandler(reader).execute(
            ListBuildsQuery(project_id=project_id, repository_id=repository_id, limit=17)
        )
    )

    assert [item.id for item in result.items] == [accepted.id]
    assert reader.list_request == (project_id, repository_id, None, 18)
    assert result.has_more is False


def test_list_builds_passes_a_compound_cursor_to_the_scoped_reader():
    project_id, repository_id = uuid4(), uuid4()
    cursor = (datetime(2026, 12, 12, tzinfo=UTC), uuid4())
    reader = BuildReaderFake(())

    asyncio.run(
        ListBuildsHandler(reader).execute(
            ListBuildsQuery(
                project_id=project_id,
                repository_id=repository_id,
                limit=20,
                after=cursor,
            )
        )
    )

    assert reader.list_request == (project_id, repository_id, cursor, 21)


def test_get_build_logs_is_project_and_repository_scoped():
    project_id, repository_id = uuid4(), uuid4()
    accepted = build(project_id=project_id, repository_id=repository_id)
    reader = BuildReaderFake((accepted,))

    result = asyncio.run(
        GetBuildLogsHandler(reader, reader).execute(
            GetBuildLogsQuery(
                project_id=project_id,
                build_id=accepted.id,
            )
        )
    )

    assert result.build_id == accepted.id
    assert result.generation == accepted.generation
    assert result.content == "build step output"
    assert reader.log_request == (project_id, repository_id, accepted.id)


def test_get_build_logs_rejects_builds_outside_the_project():
    accepted = build()
    reader = BuildReaderFake((accepted,))

    with pytest.raises(HubApplicationError, match="Build was not found"):
        asyncio.run(
            GetBuildLogsHandler(reader, reader).execute(
                GetBuildLogsQuery(
                    project_id=uuid4(),
                    build_id=accepted.id,
                )
            )
        )

    assert reader.log_request is None
