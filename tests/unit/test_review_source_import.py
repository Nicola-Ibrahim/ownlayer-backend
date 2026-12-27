import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from hub.application.interfaces.source_control import (
    GitHubConnectionAccess,
    GitHubInstallation,
    SourceArchiveFile,
    SourceArchiveInspection,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.source.review_source_import import (
    ReviewSourceImportHandler,
    ReviewSourceImportQuery,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider


def test_source_import_review_is_scoped_and_never_returns_file_contents():
    project_id, connector_id = uuid4(), uuid4()
    access = AsyncMock()
    access.get_github_connection_access.return_value = GitHubConnectionAccess(
        connection=SourceControlConnection(
            connector_id,
            project_id,
            SourceControlProvider.GITHUB,
            "customer",
            uuid4(),
            installation_id=456,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
        ),
        installation=GitHubInstallation(installation_id=456),
        authorizing_user_id=987654,
        authorizing_user_login="octocat",
    )
    inspector = Mock()
    inspector.inspect.return_value = SourceArchiveInspection(
        sha256="a" * 64,
        expanded_size_bytes=19,
        files=(
            SourceArchiveFile(
                path=".env",
                size_bytes=19,
                sha256="b" * 64,
                warnings=("environment_file",),
            ),
        ),
    )
    query = ReviewSourceImportQuery(
        project_id=project_id,
        connector_id=connector_id,
        archive=b"secret source contents",
    )

    handler = ReviewSourceImportHandler(access, inspector)
    result = asyncio.run(handler.execute(query))

    access.get_github_connection_access.assert_awaited_once_with(
        project_id=project_id, connector_id=connector_id
    )
    inspector.inspect.assert_called_once_with(b"secret source contents")
    assert result.archive_sha256 == "a" * 64
    assert result.files[0].warnings == ("environment_file",)
    assert "secret source contents" not in repr(query)
    assert "secret source contents" not in result.model_dump_json()


def test_source_import_review_requires_connected_provider():
    access = AsyncMock()
    error = HubApplicationError("connector_not_found", "Not found", kind="not_found")
    access.get_github_connection_access.side_effect = error
    inspector = Mock()
    query = ReviewSourceImportQuery(project_id=uuid4(), connector_id=uuid4(), archive=b"zip data")

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(ReviewSourceImportHandler(access, inspector).execute(query))

    assert failure.value.code == "connector_not_found"
    inspector.inspect.assert_not_called()
