"""Review a source archive before any files are published to GitHub."""

import asyncio
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretBytes

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.source_control import (
    MAX_SOURCE_ARCHIVE_BYTES,
    SourceArchiveInspector,
    SourceArchiveWarning,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_github_connection_access,
)


class SourceImportFileReview(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    path: str
    size_bytes: int
    sha256: str
    warnings: tuple[SourceArchiveWarning, ...]


class SourceImportReviewResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    import_id: UUID
    archive_sha256: str
    expanded_size_bytes: int
    files: tuple[SourceImportFileReview, ...]
    warning: str = (
        "Filename checks are indicators only. Review every file and remove credentials "
        "before publishing; this is not complete secret detection. Acknowledging a GitHub "
        "Actions workflow file may allow that workflow to run when the repository is created."
    )


class ReviewSourceImportQuery(BaseModel, Query[SourceImportReviewResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.source_import.review", resource="source_control"
    )

    project_id: UUID
    connector_id: UUID
    archive: SecretBytes = Field(repr=False)


@query_handler(ReviewSourceImportQuery)
class ReviewSourceImportHandler:
    def __init__(
        self,
        connections: SourceControlConnectionRepository,
        inspector: SourceArchiveInspector,
    ) -> None:
        self._connections = connections
        self._inspector = inspector

    async def execute(self, query: ReviewSourceImportQuery) -> SourceImportReviewResult:
        await get_github_connection_access(
            self._connections, project_id=query.project_id, connector_id=query.connector_id
        )
        archive = query.archive.get_secret_value()
        if len(archive) > MAX_SOURCE_ARCHIVE_BYTES:
            raise HubApplicationError(
                "source_archive_too_large",
                "Source archive exceeds the upload size limit",
                kind="response_too_large",
            )
        inspection = await asyncio.to_thread(self._inspector.inspect, archive)
        return SourceImportReviewResult(
            import_id=uuid4(),
            archive_sha256=inspection.sha256,
            expanded_size_bytes=inspection.expanded_size_bytes,
            files=tuple(
                SourceImportFileReview(
                    path=item.path,
                    size_bytes=item.size_bytes,
                    sha256=item.sha256,
                    warnings=item.warnings,
                )
                for item in inspection.files
            ),
        )
