"""PostgreSQL durability for accepted source-control provider mutations."""

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from conftest import add_test_organization
from pydantic import SecretBytes
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session
from test_foundation_postgres import async_engine_for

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
from hub.domain.source_control.source_preparation import SourcePreparation
from hub.infra.persistence.authorization import SQLAlchemyAuthorizationRepository
from hub.infra.persistence.outbox import SQLAlchemyTransactionalOutbox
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
    RepositoryRow,
    SourceControlConnectionRow,
)
from hub.infra.persistence.source_control.operation_models import (
    PrivateRepositoryCreationRow,
    SourceImportArchiveRow,
    SourceImportRow,
)
from hub.infra.persistence.source_control.preparation_mapping import (
    source_preparation_values,
)
from hub.infra.persistence.source_control.preparation_models import SourcePreparationRow
from hub.messages.source_control import (
    PRIVATE_REPOSITORY_CREATION_TOPIC,
    SOURCE_IMPORT_TOPIC,
)
from identity.contracts import AuthenticatedPrincipal
from identity.infra.authority import SQLAlchemyIdentityUserDirectory
from identity.infra.persistence.models.session import SessionRow
from identity.infra.persistence.models.user import UserRow
from shared.db.unit_of_work import SQLAlchemyUnitOfWork
from shared.outbox.model import OutboxMessage
from worker.persistence.source_operations import SQLAlchemyExternalSourceOperationExecution
from worker.persistence.source_preparation import SQLAlchemySourcePreparationExecutionRepository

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
                SQLAlchemyTransactionalOutbox(session),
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
                session, SQLAlchemyIdentityUserDirectory(session)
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
            outbox = SQLAlchemyTransactionalOutbox(session)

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
                SQLAlchemyTransactionalOutbox(session),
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
                session, SQLAlchemyIdentityUserDirectory(session)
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


def test_worker_completes_private_repository_creation_atomically(postgres_engine):
    user_id, project_id, connector_id = _seed_source_context(postgres_engine)
    database = async_engine_for(postgres_engine)

    async def execute_and_read():
        async with AsyncSession(database) as session:
            handler = RequestPrivateRepositoryCreationHandler(
                SQLAlchemySourceControlConnectionRepository(session),
                SQLAlchemyPrivateRepositoryCreationRepository(session),
                SQLAlchemyTransactionalOutbox(session),
                AuthenticatedPrincipal(user_id, uuid4()),
            )
            accepted = await SQLAlchemyUnitOfWork(session).run(
                lambda: handler.execute(
                    RequestPrivateRepositoryCreationCommand(
                        project_id=project_id,
                        connector_id=connector_id,
                        name="worker-created-repository",
                        description=None,
                    )
                )
            )
            operation = await SQLAlchemyPrivateRepositoryCreationRepository(session).get(
                accepted.creation_id
            )
            connection = await SQLAlchemySourceControlConnectionRepository(
                session
            ).get_source_control_connection(project_id=project_id, connector_id=connector_id)
            assert operation is not None and connection is not None

        candidate = connection.connect_repository(
            repository_id=uuid4(),
            provider_repository_id="123456789",
            slug="customer/worker-created-repository",
            web_url="https://github.com/customer/worker-created-repository",
            default_branch="main",
        )
        completed = operation.succeed(
            provider_repository_id=candidate.provider_repository_id,
            slug=candidate.slug.value,
            web_url=candidate.web_url,
            default_branch=candidate.default_branch,
        )
        execution = SQLAlchemyExternalSourceOperationExecution(
            async_sessionmaker(database, expire_on_commit=False)
        )
        assert await execution.complete_creation(
            expected=operation, completed=completed, candidate=candidate
        )

        async with AsyncSession(database) as session:
            persisted = await session.get(PrivateRepositoryCreationRow, operation.id)
            repository = await session.get(RepositoryRow, candidate.id)
            assert persisted is not None
            assert persisted.status == "succeeded"
            assert persisted.provider_repository_id == candidate.provider_repository_id
            assert repository is not None and repository.connected
            assert repository.connector_id == connector_id

    try:
        asyncio.run(execute_and_read())
    finally:
        asyncio.run(database.dispose())


def test_worker_completes_source_import_and_removes_archive_atomically(postgres_engine):
    user_id, project_id, connector_id = _seed_source_context(postgres_engine)
    archive = b"worker source import archive"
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

    async def execute_and_read():
        async with AsyncSession(database) as session:
            handler = RequestSourceImportHandler(
                SQLAlchemySourceControlConnectionRepository(session),
                SQLAlchemySourceImportRepository(session),
                SQLAlchemyTransactionalOutbox(session),
                Inspector(),
                AuthenticatedPrincipal(user_id, uuid4()),
            )
            accepted = await SQLAlchemyUnitOfWork(session).run(
                lambda: handler.execute(
                    RequestSourceImportCommand(
                        project_id=project_id,
                        connector_id=connector_id,
                        archive_sha256=digest,
                        repository_name="worker-imported-repository",
                        archive=SecretBytes(archive),
                    )
                )
            )

        execution = SQLAlchemyExternalSourceOperationExecution(
            async_sessionmaker(database, expire_on_commit=False)
        )
        context = await execution.load_import(accepted.import_id)
        assert context is not None and context.connection is not None
        candidate = context.connection.connect_repository(
            repository_id=uuid4(),
            provider_repository_id="987654321",
            slug="customer/worker-imported-repository",
            web_url="https://github.com/customer/worker-imported-repository",
            default_branch="main",
        )
        completed = context.operation.succeed(
            repository_id=candidate.id,
            provider_repository_id=candidate.provider_repository_id,
            slug=candidate.slug.value,
            web_url=candidate.web_url,
            default_branch=candidate.default_branch,
        )
        assert await execution.complete_import(
            expected=context.operation, completed=completed, candidate=candidate
        )

        async with AsyncSession(database) as session:
            persisted = await session.get(SourceImportRow, accepted.import_id)
            repository = await session.get(RepositoryRow, candidate.id)
            archived = await session.get(SourceImportArchiveRow, accepted.import_id)
            assert persisted is not None
            assert persisted.status == "succeeded"
            assert persisted.completed_at is not None
            assert persisted.repository_id == candidate.id
            assert repository is not None and repository.connected
            assert archived is None

    try:
        asyncio.run(execute_and_read())
    finally:
        asyncio.run(database.dispose())


def test_worker_source_preparation_recovery_excludes_terminal_expired_rows(postgres_engine):
    user_id, project_id, connector_id = _seed_source_context(postgres_engine)
    repository_ids = uuid4(), uuid4()
    now = datetime.now(UTC)
    pending = SourcePreparation.request(
        preparation_id=uuid4(),
        project_id=project_id,
        repository_id=repository_ids[0],
        requested_ref="main",
        now=now - timedelta(hours=1),
    )
    terminal = SourcePreparation.request(
        preparation_id=uuid4(),
        project_id=project_id,
        repository_id=repository_ids[1],
        requested_ref="main",
        now=now - timedelta(hours=1),
    ).expire(now=now)
    database = async_engine_for(postgres_engine)
    with Session(postgres_engine) as session, session.begin():
        session.add_all(
            RepositoryRow(
                id=repository_id,
                project_id=project_id,
                connector_id=connector_id,
                provider="github",
                provider_repository_id=str(repository_id.int),
                slug=f"customer/{repository_id.hex[:12]}",
                web_url=f"https://github.com/customer/{repository_id.hex[:12]}",
                default_branch="main",
            )
            for repository_id in repository_ids
        )
        session.add_all(
            SourcePreparationRow(**source_preparation_values(preparation))
            for preparation in (pending, terminal)
        )

    async def recover():
        queue = SQLAlchemySourcePreparationExecutionRepository(
            async_sessionmaker(database, expire_on_commit=False)
        )
        return await queue.recoverable()

    try:
        assert asyncio.run(recover()) == ((pending.id, pending.generation),)
    finally:
        asyncio.run(database.dispose())
