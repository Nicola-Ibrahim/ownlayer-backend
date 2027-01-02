import asyncio
import hashlib
from io import BytesIO
from unittest.mock import AsyncMock
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from pydantic import SecretBytes

from backend_core.mediator.registry import HANDLER_METADATA
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.source_control import (
    SourceControlConnectionRepository,
    SourceImportRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.source.request_source_import import (
    GetSourceImportHandler,
    GetSourceImportQuery,
    RequestSourceImportCommand,
    RequestSourceImportHandler,
)
from hub.application.source_control.source.review_source_import import ReviewSourceImportHandler
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.source_import import SourceImportStatus
from hub.infra.source_control.archive import ZipSourceArchiveInspector
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.source_control import (
    import_source,
)


def test_source_import_review_is_not_classified_as_external_io() -> None:
    metadata = getattr(ReviewSourceImportHandler, HANDLER_METADATA)
    assert not metadata.external_io


def archive_bytes(files: dict[str, bytes]) -> bytes:
    archive = BytesIO()
    with ZipFile(archive, "w", ZIP_DEFLATED) as source:
        for path, content in files.items():
            source.writestr(f"customer-project/{path}", content)
    return archive.getvalue()


def connection(project_id, connector_id):
    return SourceControlConnection(
        connector_id,
        project_id,
        SourceControlProvider.GITHUB,
        "customer",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )


def _handler(integration):
    connections = AsyncMock(spec=SourceControlConnectionRepository)
    connections.get_source_control_connection.return_value = integration
    imports = AsyncMock(spec=SourceImportRepository)
    imports.add.return_value = True
    outbox = AsyncMock(spec=TransactionalOutbox)
    handler = RequestSourceImportHandler(
        connections,
        imports,
        outbox,
        ZipSourceArchiveInspector(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )
    return handler, connections, imports, outbox


def _command(project_id, connector_id, archive, **decisions):
    return RequestSourceImportCommand(
        project_id=project_id,
        connector_id=connector_id,
        archive_sha256=hashlib.sha256(archive).hexdigest(),
        repository_name="sample",
        archive=SecretBytes(archive),
        **decisions,
    )


def test_publish_import_stages_reviewed_archive_and_schedules_worker():
    project_id, connector_id = uuid4(), uuid4()
    archive = archive_bytes({"src/main.py": b"app = 'safe'\n", ".env": b"SECRET=hidden"})
    handler, connections, imports, outbox = _handler(connection(project_id, connector_id))
    command = _command(project_id, connector_id, archive, exclude_paths=(".env",))

    result = asyncio.run(handler.execute(command))

    assert result.project_id == project_id
    assert result.status is SourceImportStatus.PENDING
    assert result.slug is None
    (source_import,) = imports.add.await_args.args
    assert source_import.archive_sha256 == hashlib.sha256(archive).hexdigest()
    assert source_import.requested_by == handler._principal.user_id
    assert source_import.installation_id == 456
    assert imports.add.await_args.kwargs["archive"] == archive
    outbox.schedule.assert_awaited_once_with(import_source(source_import.id))
    connections.get_source_control_connection.assert_awaited_once_with(
        project_id=project_id, connector_id=connector_id, for_update=True
    )


def test_publish_import_requires_review_decision_for_sensitive_files():
    project_id, connector_id = uuid4(), uuid4()
    archive = archive_bytes({"main.py": b"ok", ".env": b"SECRET=hidden"})
    handler, _, imports, outbox = _handler(connection(project_id, connector_id))

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(_command(project_id, connector_id, archive)))

    assert failure.value.code == "source_import_review_required"
    imports.add.assert_not_awaited()
    outbox.schedule.assert_not_awaited()


def test_publish_import_requires_explicit_acknowledgement_for_provider_workflows():
    project_id, connector_id = uuid4(), uuid4()
    archive = archive_bytes(
        {".github/workflows/deploy.yml": b"name: deploy", "main.py": b"app = True"}
    )
    handler, _, imports, outbox = _handler(connection(project_id, connector_id))
    command = _command(project_id, connector_id, archive)

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))
    assert failure.value.code == "source_import_review_required"
    imports.add.assert_not_awaited()

    acknowledged = command.model_copy(
        update={"approved_warning_paths": (".github/workflows/deploy.yml",)}
    )
    result = asyncio.run(handler.execute(acknowledged))
    assert result.status is SourceImportStatus.PENDING
    imports.add.assert_awaited_once()
    outbox.schedule.assert_awaited_once()


def test_publish_import_rejects_archive_different_from_review_before_staging():
    project_id, connector_id = uuid4(), uuid4()
    archive = archive_bytes({"main.py": b"changed"})
    handler, _, imports, outbox = _handler(connection(project_id, connector_id))
    command = _command(project_id, connector_id, archive).model_copy(
        update={"archive_sha256": "0" * 64}
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "source_archive_changed"
    imports.add.assert_not_awaited()
    outbox.schedule.assert_not_awaited()


def test_source_import_status_query_is_project_scoped():
    project_id, connector_id = uuid4(), uuid4()
    archive = archive_bytes({"main.py": b"safe"})
    handler, _, imports, _ = _handler(connection(project_id, connector_id))
    accepted = asyncio.run(handler.execute(_command(project_id, connector_id, archive)))
    imports.get.return_value = imports.add.await_args.args[0]
    query_handler = GetSourceImportHandler(imports)

    result = asyncio.run(
        query_handler.execute(
            GetSourceImportQuery(project_id=project_id, import_id=accepted.import_id)
        )
    )

    assert result.import_id == accepted.import_id
    assert result.status is SourceImportStatus.PENDING


def test_source_import_status_query_exposes_persisted_failure():
    project_id, connector_id = uuid4(), uuid4()
    archive = archive_bytes({"main.py": b"safe"})
    handler, _, imports, _ = _handler(connection(project_id, connector_id))
    accepted = asyncio.run(handler.execute(_command(project_id, connector_id, archive)))
    failed = imports.add.await_args.args[0].fail(error_code="provider_failure")
    imports.get.return_value = failed

    result = asyncio.run(
        GetSourceImportHandler(imports).execute(
            GetSourceImportQuery(project_id=project_id, import_id=accepted.import_id)
        )
    )

    assert result.status is SourceImportStatus.FAILED
    assert result.error_code == "provider_failure"
