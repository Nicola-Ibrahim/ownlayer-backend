"""Read bounded logs for a project-scoped build."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.delivery import BuildLogReader, BuildRepository
from hub.application.shared.errors import HubApplicationError
from shared.mediator import AuthorizationMetadata, Query, query_handler


class GetBuildLogsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    build_id: UUID
    generation: int
    content: str = Field(repr=False)


class GetBuildLogsQuery(BaseModel, Query[GetBuildLogsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.builds.get", resource="repository"
    )

    project_id: UUID
    build_id: UUID


@query_handler(GetBuildLogsQuery)
class GetBuildLogsHandler:
    def __init__(self, builds: BuildRepository, logs: BuildLogReader) -> None:
        self._builds = builds
        self._logs = logs

    async def execute(self, query: GetBuildLogsQuery) -> GetBuildLogsResult:
        build = await self._builds.get_in_project(
            project_id=query.project_id, build_id=query.build_id
        )
        if build is None:
            raise HubApplicationError("build_not_found", "Build was not found", kind="not_found")
        content = await self._logs.get_logs(
            project_id=query.project_id,
            repository_id=build.repository_id,
            build_id=query.build_id,
        )
        return GetBuildLogsResult(
            build_id=build.id, generation=build.generation, content=content or ""
        )
