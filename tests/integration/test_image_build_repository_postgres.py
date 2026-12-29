"""PostgreSQL persistence and optimistic concurrency for Build aggregates."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from conftest import add_test_organization
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from test_foundation_postgres import async_engine_for

from hub.application.source_control.connections.disconnect_github import (
    DisconnectGitHubCommand,
    DisconnectGitHubHandler,
)
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.errors import DomainError
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.infra.persistence.delivery.image_build_models import ImageBuildExecutionLogRow
from hub.infra.persistence.delivery.image_builds import SQLAlchemyImageBuildRepository
from hub.infra.persistence.projects.models import ProjectMembershipRow, ProjectRow
from hub.infra.persistence.source_control.connections import (
    SQLAlchemySourceControlConnectionRepository,
    SQLAlchemySourceControlQueries,
)
from hub.infra.persistence.source_control.models import (
    RepositoryAccessRow,
    RepositoryRow,
    SourceControlConnectionRow,
)
from hub.infra.persistence.source_control.repositories import (
    SQLAlchemyConnectedRepositoryStore,
)
from identity.infra.persistence.models.user import UserRow

pytestmark = pytest.mark.postgres


def test_build_repository_roundtrips_aggregate_and_rejects_stale_version(postgres_engine):
    user_id, project_id, connector_id, repository_id = (uuid4() for _ in range(4))
    with Session(postgres_engine) as session, session.begin():
        session.add(UserRow(id=user_id, username=f"build-owner-{user_id}"))
        organization_id = add_test_organization(session, user_id)
        session.add_all(
            [
                ProjectRow(
                    id=project_id,
                    organization_id=organization_id,
                    name=f"build-project-{project_id}",
                ),
            ]
        )
        session.flush()
        session.add(
            SourceControlConnectionRow(
                id=connector_id,
                project_id=project_id,
                provider="github",
                account_login="build-test-account",
                installation_id=456,
                account_id=789,
                github_user_id=987654,
                github_user_login="build-owner",
                connected_by=user_id,
            )
        )
        session.flush()
        session.add(
            RepositoryRow(
                id=repository_id,
                project_id=project_id,
                connector_id=connector_id,
                provider="github",
                provider_repository_id=str(uuid4().int),
                slug="build-test/repository",
                web_url="https://github.com/build-test/repository",
                default_branch="main",
            )
        )

    async def verify_provider_context() -> None:
        async with AsyncSession(async_engine_for(postgres_engine)) as session:
            provider_context = await SQLAlchemySourceControlQueries(
                session
            ).get_repository_provider_context(project_id=project_id, repository_id=repository_id)
            assert provider_context is not None
            assert provider_context.repository_slug == "build-test/repository"
            assert provider_context.repository_connected
            assert provider_context.connector_connected
            assert provider_context.installation_id == 456

    asyncio.run(verify_provider_context())

    now = datetime.now(UTC)
    target = InfrastructureTarget(
        id="isolated-builder",
        name="Isolated builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="BACKEND_BUILD_TARGET",
        capacity=Capacity(1, 8000, 8_000_000_000, 50_000_000_000),
    )
    build = ImageBuild.accept(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=repository_id,
        target=target,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=now,
    )
    stale = build
    database = async_engine_for(postgres_engine)

    async def persist() -> ImageBuild:
        async with AsyncSession(database) as session, session.begin():
            repository = SQLAlchemyImageBuildRepository(session)
            available = await repository.lock_build_capacity(
                target_id=target.id,
                capacity=target.capacity,
            )
            available.require_available()
            await repository.add(build)
            full = await repository.lock_build_capacity(
                target_id=target.id,
                capacity=target.capacity,
            )
            with pytest.raises(DomainError, match="capacity is exhausted"):
                full.require_available()
        async with AsyncSession(database) as session, session.begin():
            repository = SQLAlchemyImageBuildRepository(session)
            restored = await repository.get(
                project_id=project_id, repository_id=repository_id, build_id=build.id
            )
            assert restored == build
            assert (
                await repository.get(
                    project_id=uuid4(), repository_id=repository_id, build_id=build.id
                )
                is None
            )
            assert restored is not None
            started = restored.start(
                generation=1,
                provider_reference="remote-build-1",
                claim_token=uuid4(),
                claim_expires_at=now + timedelta(minutes=5),
                now=now + timedelta(seconds=1),
            )
            assert await repository.save(started)
        async with AsyncSession(database) as session, session.begin():
            repository = SQLAlchemyImageBuildRepository(session)
            late_start = stale.start(
                generation=1,
                provider_reference="late-build-start",
                claim_token=uuid4(),
                claim_expires_at=now + timedelta(minutes=5),
                now=now + timedelta(seconds=2),
            )
            assert not await repository.save(late_start)
            running = await repository.get(
                project_id=project_id, repository_id=repository_id, build_id=build.id
            )
            assert running is not None and running.version == 1
            artifact = OciImageArtifact(
                id=uuid4(),
                build_id=build.id,
                project_id=project_id,
                repository_id=repository_id,
                source_revision=running.source_revision,
                configuration_digest=running.configuration_digest,
                architecture=running.architecture,
                registry="ghcr.io",
                image_repository="build-test/repository",
                digest="sha256:" + "c" * 64,
                created_at=now + timedelta(seconds=3),
            )
            succeeded = running.succeed(
                generation=1,
                claim_token=running.claim_token,
                artifact=artifact,
                now=now + timedelta(seconds=4),
            )
            assert await repository.save(succeeded)
        async with AsyncSession(database) as session:
            repository = SQLAlchemyImageBuildRepository(session)
            persisted = await repository.get(
                project_id=project_id, repository_id=repository_id, build_id=build.id
            )
            assert persisted == succeeded
            session.add(
                ImageBuildExecutionLogRow(
                    build_id=build.id,
                    generation=build.generation,
                    content="Build completed successfully",
                )
            )
            await session.flush()
            assert (
                await repository.get_logs(
                    project_id=project_id,
                    repository_id=repository_id,
                    build_id=build.id,
                )
                == "Build completed successfully"
            )
            assert (
                await repository.get_logs(
                    project_id=uuid4(),
                    repository_id=repository_id,
                    build_id=build.id,
                )
                is None
            )
            assert await repository.list(
                project_id=project_id,
                repository_id=repository_id,
                after=None,
                limit=50,
            ) == (succeeded,)
            assert (
                await repository.list(
                    project_id=uuid4(),
                    repository_id=repository_id,
                    after=None,
                    limit=50,
                )
                == ()
            )
        async with AsyncSession(database) as session, session.begin():
            integrations = SQLAlchemyConnectedRepositoryStore(session)
            repository_state = await integrations.get_repository_state(
                project_id=project_id, repository_id=repository_id
            )
            assert repository_state is not None and repository_state.connected
            await integrations.save_repository(repository_state.disconnect())
            await integrations.revoke_all_repository_access(
                project_id=project_id, repository_id=repository_id
            )
            assert (
                await SQLAlchemyImageBuildRepository(session).get(
                    project_id=project_id, repository_id=repository_id, build_id=build.id
                )
                == succeeded
            )
            assert (
                await integrations.get_repository_state(
                    project_id=project_id, repository_id=repository_id
                )
                == repository_state.disconnect()
            )
            disconnected = await integrations.get_repository_state(
                project_id=project_id, repository_id=repository_id
            )
            assert disconnected is not None
            candidate = SourceControlConnection(
                connector_id,
                project_id,
                SourceControlProvider.GITHUB,
                "build-test-account",
                user_id,
                installation_id=456,
                account_id=789,
                github_user_id=987654,
                github_user_login="octocat",
            ).connect_repository(
                repository_id=uuid4(),
                provider_repository_id=disconnected.provider_repository_id,
                slug="build-test/repository",
                web_url="https://github.com/build-test/repository",
                default_branch="trunk",
            )
            reconnected = disconnected.reconnect(candidate)
            await integrations.connect_repository(reconnected)
            assert (
                await integrations.get_repository_state(
                    project_id=project_id, repository_id=repository_id
                )
                == reconnected
            )
            assert (
                await SQLAlchemyImageBuildRepository(session).get(
                    project_id=project_id, repository_id=repository_id, build_id=build.id
                )
                == succeeded
            )
        return succeeded

    try:
        result = asyncio.run(persist())
        assert result.deployable_artifact is not None

        retry_build = ImageBuild.accept(
            build_id=uuid4(),
            project_id=project_id,
            repository_id=repository_id,
            target=target,
            source_revision=SourceRevision("b" * 40),
            architecture="linux_amd64",
            now=now,
        )

        async def persist_failed_retry() -> None:
            async with AsyncSession(database) as session, session.begin():
                repository = SQLAlchemyImageBuildRepository(session)
                await repository.add(retry_build)
                running = retry_build.start(
                    generation=retry_build.generation,
                    provider_reference="retry-build",
                    claim_token=uuid4(),
                    claim_expires_at=now + timedelta(minutes=5),
                    now=now + timedelta(seconds=1),
                )
                assert await repository.save(running)
                failed = running.fail(
                    generation=running.generation,
                    claim_token=running.claim_token,
                    failure_code="builder_unavailable",
                    now=now + timedelta(seconds=2),
                )
                assert await repository.save(failed)

        asyncio.run(persist_failed_retry())

        async def retry_concurrently():
            async def accept_retry():
                async with AsyncSession(database) as session, session.begin():
                    repository = SQLAlchemyImageBuildRepository(session)
                    failed = await repository.get_in_project(
                        project_id=project_id, build_id=retry_build.id
                    )
                    assert failed is not None
                    retried = failed.retry(now=now + timedelta(seconds=3), max_attempts=3)
                    return await repository.save_retry_request(
                        build=retried,
                        requester_id=user_id,
                        key="retry-concurrent-1",
                    )

            return await asyncio.gather(accept_retry(), accept_retry())

        retry_attempts = asyncio.run(retry_concurrently())
        assert retry_attempts.count(None) == 0
        assert sorted(attempt.replayed for attempt in retry_attempts if attempt) == [False, True]
        assert {attempt.generation for attempt in retry_attempts if attempt} == {2}

        async def verify_generation() -> None:
            async with AsyncSession(database) as session:
                retried_build = await SQLAlchemyImageBuildRepository(session).get_in_project(
                    project_id=project_id, build_id=retry_build.id
                )
                assert retried_build is not None and retried_build.generation == 2

        asyncio.run(verify_generation())
    finally:
        asyncio.run(database.dispose())


def test_disconnect_source_control_disables_its_repositories_and_revokes_access(postgres_engine):
    user_id, project_id, connector_id, repository_id = (uuid4() for _ in range(4))
    with Session(postgres_engine) as session, session.begin():
        session.add(UserRow(id=user_id, username=f"connector-owner-{user_id}"))
        organization_id = add_test_organization(session, user_id)
        session.add_all(
            [
                ProjectRow(
                    id=project_id,
                    organization_id=organization_id,
                    name=f"connector-project-{project_id}",
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                SourceControlConnectionRow(
                    id=connector_id,
                    project_id=project_id,
                    provider="github",
                    account_login="disconnect-test-account",
                    installation_id=457,
                    account_id=790,
                    connected_by=user_id,
                ),
                ProjectMembershipRow(
                    user_id=user_id,
                    project_id=project_id,
                    organization_id=organization_id,
                    role="developer",
                ),
            ]
        )
        session.flush()
        session.add(
            RepositoryRow(
                id=repository_id,
                project_id=project_id,
                connector_id=connector_id,
                provider="github",
                provider_repository_id=str(uuid4().int),
                slug="disconnect-test/repository",
                web_url="https://github.com/disconnect-test/repository",
                default_branch="main",
            )
        )
        session.flush()
        session.add(
            RepositoryAccessRow(
                project_id=project_id,
                repository_id=repository_id,
                user_id=user_id,
                role="editor",
            )
        )

    database = async_engine_for(postgres_engine)

    async def disconnect() -> None:
        async with AsyncSession(database) as session, session.begin():
            integrations = SQLAlchemyConnectedRepositoryStore(session)
            connections = SQLAlchemySourceControlConnectionRepository(session)
            result = await DisconnectGitHubHandler(connections, integrations).execute(
                DisconnectGitHubCommand(
                    project_id=project_id,
                    connector_id=connector_id,
                )
            )
            assert result.project_id == project_id
            assert result.connector_id == connector_id
            connector = await connections.get_source_control_connection(
                project_id=project_id,
                connector_id=connector_id,
            )
            repository = await integrations.get_repository_state(
                project_id=project_id,
                repository_id=repository_id,
            )
            assert connector is not None and not connector.connected
            assert repository is not None and not repository.connected
            assert await session.get(RepositoryAccessRow, (repository_id, user_id)) is None
            row = await session.get(SourceControlConnectionRow, connector_id)
            assert row is not None
            assert row.installation_id is None
            assert not row.connected

    try:
        asyncio.run(disconnect())
    finally:
        asyncio.run(database.dispose())


def test_project_membership_deletion_cascades_repository_access(postgres_engine):
    user_id, project_id, connector_id, repository_id = (uuid4() for _ in range(4))
    with Session(postgres_engine) as session, session.begin():
        session.add(UserRow(id=user_id, username=f"membership-cascade-{user_id}"))
        organization_id = add_test_organization(session, user_id)
        session.add_all(
            [
                ProjectRow(
                    id=project_id,
                    organization_id=organization_id,
                    name=f"membership-project-{project_id}",
                ),
            ]
        )
        session.flush()
        session.add(
            ProjectMembershipRow(
                user_id=user_id,
                project_id=project_id,
                organization_id=organization_id,
                role="developer",
            )
        )
        session.add(
            SourceControlConnectionRow(
                id=connector_id,
                project_id=project_id,
                provider="github",
                account_login=f"account-{connector_id}",
                installation_id=458,
                account_id=791,
                connected_by=user_id,
            )
        )
        session.flush()
        session.add(
            RepositoryRow(
                id=repository_id,
                project_id=project_id,
                connector_id=connector_id,
                provider="github",
                provider_repository_id=str(uuid4().int),
                slug="membership-cascade/repository",
                web_url="https://github.com/membership-cascade/repository",
                default_branch="main",
            )
        )
        session.flush()
        session.add(
            RepositoryAccessRow(
                project_id=project_id,
                repository_id=repository_id,
                user_id=user_id,
                role="editor",
            )
        )
        session.flush()

        session.execute(
            delete(ProjectMembershipRow).where(
                ProjectMembershipRow.project_id == project_id,
                ProjectMembershipRow.user_id == user_id,
            )
        )

        remaining = session.scalar(select(func.count()).select_from(RepositoryAccessRow))
        assert remaining == 0
