"""PostgreSQL durability for accepted source-control provider mutations."""

import asyncio
from hashlib import sha256
from uuid import uuid4

import pytest
from conftest import add_test_organization
from pydantic import SecretBytes
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from test_foundation_postgres import async_engine_for

from hub.application.interfaces.source_control import (
    SourceArchiveContent,
    SourceArchiveFile,
    SourceArchiveInspection,
)
from hub.application.messages.source_control import (
    PRIVATE_REPOSITORY_CREATION,
    SOURCE_IMPORT_EXECUTION,
)
from hub.application.source_control.repositories.create_private_repository import (
    CreatePrivateRepositoryCommand,
    CreatePrivateRepositoryHandler,
)
from hub.application.source_control.source.publish_source_import import (
    PublishSourceImportCommand,
    PublishSourceImportHandler,
)
from hub.domain.source_control.repository_creation import RepositoryCreationStatus
from hub.infra.persistence.models.external_source_operations import (
    PrivateRepositoryCreationRow,
    SourceImportArchiveRow,
    SourceImportRow,
)
from hub.infra.persistence.models.project import ProjectRow
from hub.infra.persistence.models.source_control import SourceControlConnectionRow
from hub.infra.persistence.outbox import SQLAlchemyTransactionalOutbox
from hub.infra.persistence.repositories.external_source_operations import (
    SQLAlchemyPrivateRepositoryCreationRepository,
    SQLAlchemySourceImportRepository,
)
from hub.infra.persistence.repositories.source_control_connection import (
    SQLAlchemySourceControlConnectionRepository,
)
from identity.contracts import AuthenticatedPrincipal
from identity.infra.persistence.models.user import UserRow
from shared.db.unit_of_work import SQLAlchemyUnitOfWork
from shared.outbox.model import OutboxMessage

pytestmark = pytest.mark.postgres


def _seed_source_context(engine):
    user_id, organization_id, project_id, connector_id = (uuid4() for _ in range(4))
    with Session(engine) as session, session.begin():
        session.add(
            UserRow(
                id=user_id,
                username=f"source-operations-{user_id}",
                is_active=True,
                security_version=1,
            )
        )
        add_test_organization(session, user_id, organization_id)
        session.add(
            ProjectRow(
                id=project_id,
                organization_id=organization_id,
                name=f"source-project-{project_id}",
            )
        )
        session.flush()
        session.add(
            SourceControlConnectionRow(
                id=connector_id,
                project_id=project_id,
                provider="github",
                account_login="customer",
                installation_id=456,
                account_id=789,
                github_user_id=987654,
                github_user_login="octocat",
                connected_by=user_id,
            )
        )
    return user_id, project_id, connector_id


def test_private_repository_acceptance_commits_operation_and_outbox_together(postgres_engine):
    user_id, project_id, connector_id = _seed_source_context(postgres_engine)
    database = async_engine_for(postgres_engine)

    async def accept_and_read():
        async with AsyncSession(database) as session:
            handler = CreatePrivateRepositoryHandler(
                SQLAlchemySourceControlConnectionRepository(session),
                SQLAlchemyPrivateRepositoryCreationRepository(session),
                SQLAlchemyTransactionalOutbox(session),
                AuthenticatedPrincipal(user_id, uuid4()),
            )
            command = CreatePrivateRepositoryCommand(
                project_id=project_id,
                connector_id=connector_id,
                name="durable-sample",
                description="A durable operation",
            )
            accepted = await SQLAlchemyUnitOfWork(session).run(lambda: handler.execute(command))
            assert accepted.status is RepositoryCreationStatus.PENDING

        async with AsyncSession(database) as session:
            creation = await session.get(PrivateRepositoryCreationRow, accepted.creation_id)
            message = await session.scalar(
                select(OutboxMessage).where(
                    OutboxMessage.topic == PRIVATE_REPOSITORY_CREATION,
                    OutboxMessage.payload["creation_id"].as_string() == str(accepted.creation_id),
                )
            )
            assert creation is not None and creation.status == "pending"
            assert message is not None

    try:
        asyncio.run(accept_and_read())
    finally:
        asyncio.run(database.dispose())


def test_source_import_archive_operation_and_outbox_roll_back_together(postgres_engine):
    user_id, project_id, connector_id = _seed_source_context(postgres_engine)
    archive = b"reviewed durable source archive"
    digest = sha256(archive).hexdigest()
    database = async_engine_for(postgres_engine)

    class Inspector:
        def inspect(self, value):
            assert value == archive
            return SourceArchiveInspection(
                sha256=digest,
                expanded_size_bytes=len(archive),
                files=(SourceArchiveFile("main.py", len(archive), digest, ()),),
            )

        def read_files(self, value, paths):
            assert value == archive
            assert paths == frozenset({"main.py"})
            return (SourceArchiveContent("main.py", b"application = True"),)

    async def stage_then_fail():
        async with AsyncSession(database) as session:
            outbox = SQLAlchemyTransactionalOutbox(session)

            class RejectingOutbox:
                async def schedule(self, message):
                    await outbox.schedule(message)
                    raise RuntimeError("reject after enqueue")

            handler = PublishSourceImportHandler(
                SQLAlchemySourceControlConnectionRepository(session),
                SQLAlchemySourceImportRepository(session),
                RejectingOutbox(),
                Inspector(),
                AuthenticatedPrincipal(user_id, uuid4()),
            )
            command = PublishSourceImportCommand(
                project_id=project_id,
                connector_id=connector_id,
                archive_sha256=digest,
                repository_name="durable-import",
                archive=SecretBytes(archive),
            )
            await SQLAlchemyUnitOfWork(session).run(lambda: handler.execute(command))

        async with AsyncSession(database) as session:
            assert (
                await session.scalar(
                    select(SourceImportRow.id).where(SourceImportRow.project_id == project_id)
                )
                is None
            )
            assert (
                await session.scalar(
                    select(SourceImportArchiveRow.import_id)
                    .join(SourceImportRow)
                    .where(SourceImportRow.project_id == project_id)
                )
                is None
            )
            assert (
                await session.scalar(
                    select(OutboxMessage.id).where(OutboxMessage.topic == SOURCE_IMPORT_EXECUTION)
                )
                is None
            )

    try:
        with pytest.raises(RuntimeError, match="reject after enqueue"):
            asyncio.run(stage_then_fail())
    finally:
        asyncio.run(database.dispose())


def test_source_import_acceptance_commits_archive_and_outbox(postgres_engine):
    user_id, project_id, connector_id = _seed_source_context(postgres_engine)
    archive = b"reviewed durable source archive"
    digest = sha256(archive).hexdigest()
    database = async_engine_for(postgres_engine)

    class Inspector:
        def inspect(self, value):
            assert value == archive
            return SourceArchiveInspection(
                sha256=digest,
                expanded_size_bytes=len(archive),
                files=(SourceArchiveFile("main.py", len(archive), digest, ()),),
            )

        def read_files(self, value, paths):
            assert value == archive
            assert paths == frozenset({"main.py"})
            return (SourceArchiveContent("main.py", b"application = True"),)

    async def accept_and_read():
        async with AsyncSession(database) as session:
            handler = PublishSourceImportHandler(
                SQLAlchemySourceControlConnectionRepository(session),
                SQLAlchemySourceImportRepository(session),
                SQLAlchemyTransactionalOutbox(session),
                Inspector(),
                AuthenticatedPrincipal(user_id, uuid4()),
            )
            command = PublishSourceImportCommand(
                project_id=project_id,
                connector_id=connector_id,
                archive_sha256=digest,
                repository_name="durable-import",
                archive=SecretBytes(archive),
            )
            accepted = await SQLAlchemyUnitOfWork(session).run(lambda: handler.execute(command))

        async with AsyncSession(database) as session:
            operation = await session.get(SourceImportRow, accepted.import_id)
            archived = await session.get(SourceImportArchiveRow, accepted.import_id)
            message = await session.scalar(
                select(OutboxMessage).where(
                    OutboxMessage.topic == SOURCE_IMPORT_EXECUTION,
                    OutboxMessage.payload["import_id"].as_string() == str(accepted.import_id),
                )
            )
            assert accepted.status.value == "pending"
            assert operation is not None and operation.status == "pending"
            assert archived is not None and archived.content == archive
            assert message is not None

    try:
        asyncio.run(accept_and_read())
    finally:
        asyncio.run(database.dispose())
