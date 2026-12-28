import asyncio
import hashlib
from io import BytesIO
from unittest.mock import AsyncMock
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from hub.application.interfaces.source_control import (
    GitHubConnectionAccess,
    GitHubInstallation,
    GitHubRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.source.publish_source_import import (
    PublishSourceImportCommand,
    PublishSourceImportHandler,
)
from hub.application.source_control.source.review_source_import import ReviewSourceImportHandler
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.infra.source_control.archive import ZipSourceArchiveInspector
from identity.contracts import AuthenticatedPrincipal
from shared.mediator.decorators import HANDLER_METADATA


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


def access_for(integration):
    access = AsyncMock()
    access.get_github_connection_access.return_value = GitHubConnectionAccess(
        connection=integration,
        installation=GitHubInstallation(installation_id=456),
        authorizing_user_id=987654,
        authorizing_user_login="octocat",
    )
    access.associate_repository.side_effect = lambda candidate, **_kwargs: candidate
    return access


def test_publish_import_requires_exact_review_and_persists_connected_repository():
    project_id, connector_id = uuid4(), uuid4()
    import_id = uuid4()
    archive = archive_bytes({"src/main.py": b"app = 'safe'\n", ".env": b"SECRET=hidden"})
    access = access_for(connection(project_id, connector_id))

    github = AsyncMock()
    github.import_private_repository.return_value = GitHubRepository(
        provider_repository_id="123",
        slug="customer/sample",
        web_url="https://github.com/customer/sample",
        default_branch="main",
        private=True,
    )
    authorization = AsyncMock()
    authorization.has_repository_write_access.return_value = True
    command = PublishSourceImportCommand(
        project_id=project_id,
        connector_id=connector_id,
        import_id=import_id,
        archive_sha256=hashlib.sha256(archive).hexdigest(),
        repository_name="sample",
        exclude_paths=(".env",),
        archive=archive,
    )
    principal = AuthenticatedPrincipal(uuid4(), uuid4())
    handler = PublishSourceImportHandler(
        access, github, authorization, ZipSourceArchiveInspector(), principal
    )

    result = asyncio.run(handler.execute(command))

    github.import_private_repository.assert_awaited_once()
    provider_call = github.import_private_repository.await_args
    assert provider_call.kwargs["import_id"] == import_id
    assert [(item.path, item.content) for item in provider_call.kwargs["files"]] == [
        ("src/main.py", b"app = 'safe'\n")
    ]
    assert result.slug == "customer/sample"
    assert result.import_id == import_id
    access.associate_repository.assert_awaited_once()


def test_publish_import_requires_review_decision_for_sensitive_files():
    project_id, connector_id = uuid4(), uuid4()
    archive = archive_bytes({"main.py": b"ok", ".env": b"SECRET=hidden"})
    access = access_for(connection(project_id, connector_id))
    github = AsyncMock()
    command = PublishSourceImportCommand(
        project_id=project_id,
        connector_id=connector_id,
        import_id=uuid4(),
        archive_sha256=hashlib.sha256(archive).hexdigest(),
        repository_name="sample",
        archive=archive,
    )
    handler = PublishSourceImportHandler(
        access,
        github,
        AsyncMock(),
        ZipSourceArchiveInspector(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "source_import_review_required"
    github.import_private_repository.assert_not_awaited()


def test_publish_import_requires_explicit_acknowledgement_for_provider_workflows():
    project_id, connector_id = uuid4(), uuid4()
    archive = archive_bytes(
        {".github/workflows/deploy.yml": b"name: deploy", "main.py": b"app = True"}
    )
    access = access_for(connection(project_id, connector_id))
    github = AsyncMock()
    github.import_private_repository.return_value = GitHubRepository(
        provider_repository_id="123",
        slug="customer/sample",
        web_url="https://github.com/customer/sample",
        default_branch="main",
        private=True,
    )
    command = PublishSourceImportCommand(
        project_id=project_id,
        connector_id=connector_id,
        import_id=uuid4(),
        archive_sha256=hashlib.sha256(archive).hexdigest(),
        repository_name="sample",
        archive=archive,
    )
    authorization = AsyncMock()
    authorization.has_repository_write_access.return_value = True
    handler = PublishSourceImportHandler(
        access,
        github,
        authorization,
        ZipSourceArchiveInspector(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))
    assert failure.value.code == "source_import_review_required"
    github.import_private_repository.assert_not_awaited()

    acknowledged_command = command.model_copy(
        update={"approved_warning_paths": (".github/workflows/deploy.yml",)}
    )
    asyncio.run(handler.execute(acknowledged_command))
    github.import_private_repository.assert_awaited_once()


def test_publish_import_rejects_archive_different_from_review_before_provider_write():
    project_id, connector_id = uuid4(), uuid4()
    archive = archive_bytes({"main.py": b"changed"})
    access = access_for(connection(project_id, connector_id))
    github = AsyncMock()
    command = PublishSourceImportCommand(
        project_id=project_id,
        connector_id=connector_id,
        import_id=uuid4(),
        archive_sha256="0" * 64,
        repository_name="sample",
        archive=archive,
    )
    handler = PublishSourceImportHandler(
        access,
        github,
        AsyncMock(),
        ZipSourceArchiveInspector(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "source_archive_changed"
    github.import_private_repository.assert_not_awaited()
