"""PostgreSQL durability for accepted source-control provider mutations."""

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from identity_test_facade import IntegrationIdentityFacade
from pydantic import SecretBytes
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session
from test_foundation_postgres import async_engine_for

from backend_core.db.unit_of_work import SQLAlchemyUnitOfWork
from conftest import add_test_organization
from hub.application.interfaces.source_control import (
    GitHubConnectionAttempt,
    SourceArchiveContent,
    SourceArchiveFile,
    SourceArchiveInspection,
)
from hub.application.source_control.repositories.request_private_repository_creation import (
    GetPrivateRepositoryCreationQuery,
    RequestPrivateRepositoryCreationCommand,
    RequestPrivateRepositoryCreationHandler,
)
from hub.application.source_control.source.request_source_import import (
    GetSourceImportQuery,
    RequestSourceImportCommand,
    RequestSourceImportHandler,
)
from hub.domain.source_control.repository_creation import RepositoryCreationStatus
from hub.infra.persistence.authorization import SQLAlchemyAuthorizationRepository
from hub.infra.persistence.projects.models import ProjectRow
from hub.infra.persistence.source_control.connections import (
    SQLAlchemyGitHubAuthorizationPersistence,
    SQLAlchemySourceControlConnectionRepository,
)
from hub.infra.persistence.source_control.imports import (
    SQLAlchemyPrivateRepositoryCreationRepository,
    SQLAlchemySourceImportRepository,
)
from hub.infra.persistence.source_control.models import (
    GitHubConnectionAttemptRow,
    SourceControlConnectionRow,
)
from hub.infra.persistence.source_control.operation_models import (
    PrivateRepositoryCreationRow,
    SourceImportArchiveRow,
    SourceImportRow,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.infra.persistence.models.session import SessionRow
from identity.infra.persistence.models.user import UserRow
from identity.infra.persistence.repositories.users import SQLAlchemyUserRepository
from ownlayer_contracts.source_control import (
    PRIVATE_REPOSITORY_CREATION_TOPIC,
    SOURCE_IMPORT_TOPIC,
)
from shared.outbox.model import OutboxMessage
from shared.outbox.writer import SQLAlchemyOutboxWriter

pytestmark = pytest.mark.postgres


def test_github_authorization_transition_is_single_use_under_concurrency(postgres_engine):
    user_id, project_id, _ = _seed_source_context(postgres_engine)
    session_id = uuid4()
    state = f"{project_id}.concurrent-callback"
    state_digest = sha256(state.encode()).hexdigest()
    now = datetime.now(UTC)
    with Session(postgres_engine) as session, session.begin():
        session.add(
            SessionRow(
                id=session_id,
                user_id=user_id,
                token_digest=sha256(b"test-session-token").hexdigest(),
                csrf_digest=sha256(b"test-csrf-token").hexdigest(),
                security_version=1,
                idle_expires_at=now + timedelta(hours=1),
                absolute_expires_at=now + timedelta(hours=2),
            )
        )
        session.flush()
        session.add(
            GitHubConnectionAttemptRow(
                state_digest=state_digest,
                project_id=project_id,
                user_id=user_id,
                session_id=session_id,
                pkce_challenge="challenge",
                status="authorize",
                installation_id=123,
                expires_at=now + timedelta(minutes=10),
            )
        )

    database = async_engine_for(postgres_engine)

    async def transition_twice():
        persistence = SQLAlchemyGitHubAuthorizationPersistence(
            async_sessionmaker(database, expire_on_commit=False)
        )
        attempt = GitHubConnectionAttempt(
            state_digest=state_digest,
            project_id=project_id,
            user_id=user_id,
            session_id=session_id,
            pkce_challenge="challenge",
            status="verifying_user",
            installation_id=123,
            expires_at=now + timedelta(minutes=10),
        )
        principal = AuthenticatedPrincipal(user_id, session_id)
        results = await asyncio.gather(
            *(
                persistence.transition_attempt(
                    principal,
                    project_id=project_id,
                    state=state,
                    now=now,
                    expected_status="authorize",
                    attempt=attempt,
                )
                for _ in range(2)
            ),
            return_exceptions=True,
        )
        assert sum(not isinstance(result, Exception) for result in results) == 1
        assert sum(isinstance(result, Exception) for result in results) == 1
        async with AsyncSession(database) as session:
            row = await session.get(GitHubConnectionAttemptRow, state_digest)
            assert row is not None and row.status == "verifying_user"

    try:
        asyncio.run(transition_twice())
    finally:
        asyncio.run(database.dispose())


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
            handler = RequestPrivateRepositoryCreationHandler(
                SQLAlchemySourceControlConnectionRepository(session),
                SQLAlchemyPrivateRepositoryCreationRepository(session),
                SQLAlchemyOutboxWriter(session),
                AuthenticatedPrincipal(user_id, uuid4()),
            )
            command = RequestPrivateRepositoryCreationCommand(
                project_id=project_id,
                connector_id=connector_id,
                name="durable-sample",
                description="A durable operation",
            )
            accepted = await SQLAlchemyUnitOfWork(session).run(lambda: handler.execute(command))
            assert accepted.status is RepositoryCreationStatus.PENDING

        async with AsyncSession(database) as session:
            creation = await session.get(PrivateRepositoryCreationRow, accepted.creation_id)
            facts = await SQLAlchemyAuthorizationRepository(
                session, IntegrationIdentityFacade(SQLAlchemyUserRepository(session))
            ).read(
                subject_id=user_id,
                operation=GetPrivateRepositoryCreationQuery(
                    project_id=project_id, creation_id=accepted.creation_id
                ),
            )
            message = await session.scalar(
                select(OutboxMessage).where(
                    OutboxMessage.topic == PRIVATE_REPOSITORY_CREATION_TOPIC,
                    OutboxMessage.payload["creation_id"].as_string() == str(accepted.creation_id),
                )
            )
            assert creation is not None and creation.status == "pending"
            assert message is not None
            assert facts.target_exists is True
            assert facts.owner_id == user_id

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
            outbox = SQLAlchemyOutboxWriter(session)

            class RejectingOutbox:
                async def schedule(self, message):
                    await outbox.schedule(message)
                    raise RuntimeError("reject after enqueue")

            handler = RequestSourceImportHandler(
                SQLAlchemySourceControlConnectionRepository(session),
                SQLAlchemySourceImportRepository(session),
                RejectingOutbox(),
                Inspector(),
                AuthenticatedPrincipal(user_id, uuid4()),
            )
            command = RequestSourceImportCommand(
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
                    select(OutboxMessage.id).where(OutboxMessage.topic == SOURCE_IMPORT_TOPIC)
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
            handler = RequestSourceImportHandler(
                SQLAlchemySourceControlConnectionRepository(session),
                SQLAlchemySourceImportRepository(session),
                SQLAlchemyOutboxWriter(session),
                Inspector(),
                AuthenticatedPrincipal(user_id, uuid4()),
            )
            command = RequestSourceImportCommand(
                project_id=project_id,
                connector_id=connector_id,
                archive_sha256=digest,
                repository_name="durable-import",
                archive=SecretBytes(archive),
            )
            accepted = await SQLAlchemyUnitOfWork(session).run(lambda: handler.execute(command))

        async with AsyncSession(database) as session:
            operation = await session.get(SourceImportRow, accepted.import_id)
            facts = await SQLAlchemyAuthorizationRepository(
                session, IntegrationIdentityFacade(SQLAlchemyUserRepository(session))
            ).read(
                subject_id=user_id,
                operation=GetSourceImportQuery(project_id=project_id, import_id=accepted.import_id),
            )
            archived = await session.get(SourceImportArchiveRow, accepted.import_id)
            message = await session.scalar(
                select(OutboxMessage).where(
                    OutboxMessage.topic == SOURCE_IMPORT_TOPIC,
                    OutboxMessage.payload["import_id"].as_string() == str(accepted.import_id),
                )
            )
            assert accepted.status.value == "pending"
            assert operation is not None and operation.status == "pending"
            assert facts.target_exists is True
            assert facts.owner_id == user_id
            assert archived is not None and archived.content == archive
            assert message is not None

    try:
        asyncio.run(accept_and_read())
    finally:
        asyncio.run(database.dispose())
