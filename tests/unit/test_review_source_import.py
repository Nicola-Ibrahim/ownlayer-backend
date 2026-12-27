import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from hub.application.interfaces.source_control import (
    SourceArchiveFile,
    SourceArchiveInspection,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.source.review_import import (
    ReviewSourceImportHandler,
    ReviewSourceImportQuery,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider


def test_source_import_review_is_scoped_and_never_returns_file_contents():
    project_id, connector_id, owner_id = uuid4(), uuid4(), uuid4()
    integration = SourceControlConnection(
        connector_id,
        project_id,
        SourceControlProvider.GITHUB,
        "customer",
        owner_id,
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    integrations = AsyncMock()
    integrations.get_source_control_connection.return_value = integration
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

    handler = ReviewSourceImportHandler(integrations, inspector)
    external_call = asyncio.run(handler.prepare(query))
    result = asyncio.run(external_call.execute())

    integrations.get_source_control_connection.assert_awaited_once_with(
        project_id=project_id, connector_id=connector_id
    )
    inspector.inspect.assert_called_once_with(b"secret source contents")
    assert result.archive_sha256 == "a" * 64
    assert result.files[0].warnings == ("environment_file",)
    assert "secret source contents" not in repr(query)
    assert "secret source contents" not in result.model_dump_json()


def test_source_import_review_requires_connected_provider():
    integrations = AsyncMock()
    integrations.get_source_control_connection.return_value = None
    inspector = Mock()
    query = ReviewSourceImportQuery(project_id=uuid4(), connector_id=uuid4(), archive=b"zip data")

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(ReviewSourceImportHandler(integrations, inspector).prepare(query))

    assert failure.value.code == "connector_not_found"
    inspector.inspect.assert_not_called()
