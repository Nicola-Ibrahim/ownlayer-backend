"""PostgreSQL persistence and aggregate coordination for deployments and environments."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from conftest import add_test_organization
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from test_foundation_postgres import async_engine_for

from hub.application.delivery.builds.queries import GetBuildQuery
from hub.application.delivery.deployments.delete import DeleteDeploymentCommand
from hub.application.environments.delete_instance import (
    DeleteEnvironmentInstanceCommand,
    DeleteEnvironmentInstanceHandler,
)
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.build import Build
from hub.domain.delivery.deployment import ApplicationEndpoint, Deployment
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
    RuntimeVariable,
    SecretReference,
)
from hub.domain.environments.instance import (
    EnvironmentDependency,
    EnvironmentInstance,
    EnvironmentInstanceStatus,
)
from hub.domain.errors import ResourceQuotaExceeded
from hub.domain.projects.environment import Environment, EnvironmentName
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from hub.infra.persistence.authorization_facts import SQLAlchemyAuthorizationFactsReader
from hub.infra.persistence.models.deployments import DeploymentExecutionLogRow
from hub.infra.persistence.models.project import (
    ProjectEnvironmentRow,
    ProjectMembershipRow,
    ProjectRow,
)
from hub.infra.persistence.models.source_control import (
    RepositoryAccessRow,
    RepositoryRow,
    SourceControlConnectionRow,
)
from hub.infra.persistence.outbox import SQLAlchemyTransactionalOutbox
from hub.infra.persistence.repositories.builds import SQLAlchemyBuildRepository
from hub.infra.persistence.repositories.connected_repository import (
    SQLAlchemyConnectedRepositoryRepository,
)
from hub.infra.persistence.repositories.deployments import SQLAlchemyDeploymentRepository
from hub.infra.persistence.repositories.environments import (
    SQLAlchemyEnvironmentInstanceRepository,
)
from hub.infra.persistence.repositories.resource import SQLAlchemyResourceRepository
from identity.infra.authority import SQLAlchemyIdentityUserDirectory
from identity.infra.persistence.models.user import UserRow

pytestmark = pytest.mark.postgres


def test_preview_request_lock_serializes_duplicate_admission(postgres_engine):
    database = async_engine_for(postgres_engine)
    project_id, instance_id = uuid4(), uuid4()

    async def verify_lock() -> bool:
        first_acquired = asyncio.Event()
        release_first = asyncio.Event()
        second_started = asyncio.Event()

        async def first_transaction() -> None:
            async with AsyncSession(database) as session, session.begin():
                await SQLAlchemyEnvironmentInstanceRepository(session).lock_request(
                    project_id=project_id,
                    instance_id=instance_id,
                )
                first_acquired.set()
                await release_first.wait()

        async def second_transaction() -> None:
            await first_acquired.wait()
            async with AsyncSession(database) as session, session.begin():
                second_started.set()
                await SQLAlchemyEnvironmentInstanceRepository(session).lock_request(
                    project_id=project_id,
                    instance_id=instance_id,
                )

        first = asyncio.create_task(first_transaction())
        second = asyncio.create_task(second_transaction())
        try:
            await second_started.wait()
            await asyncio.sleep(0.05)
            was_serialized = not second.done()
        finally:
            release_first.set()
            await asyncio.gather(first, second)
        return was_serialized

    assert asyncio.run(verify_lock())


def test_environment_cleanup_cancels_running_build_in_the_action_session(postgres_engine):
    user_id, project_id, definition_id, connector_id, repository_id = (uuid4() for _ in range(5))
    with Session(postgres_engine) as session, session.begin():
        session.add(UserRow(id=user_id, username=f"cleanup-owner-{user_id}"))
        organization_id = add_test_organization(session, user_id)
        session.add_all(
            [
                ProjectRow(
                    id=project_id,
                    organization_id=organization_id,
                    name=f"cleanup-project-{project_id}",
                ),
            ]
        )
        session.flush()
        session.add(
            ProjectEnvironmentRow(
                id=definition_id,
                organization_id=organization_id,
                project_id=project_id,
                name="preview",
            )
        )
        session.add(
            SourceControlConnectionRow(
                id=connector_id,
                project_id=project_id,
                provider="github",
                account_login=f"cleanup-account-{connector_id}",
                installation_id=459,
                account_id=792,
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
                slug="cleanup-test/service",
                web_url="https://github.com/cleanup-test/service",
                default_branch="main",
            )
        )

    now = datetime.now(UTC)
    target = InfrastructureTarget(
        id="cleanup-builder",
        name="Cleanup builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="CLEANUP_BUILDER",
        capacity=Capacity(2, 4000, 4_000_000_000, 10_000_000_000),
    )
    build = Build.accept(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=repository_id,
        target=target,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=now,
    ).start(
        generation=1,
        provider_reference="cleanup-build",
        claim_token=uuid4(),
        claim_expires_at=now + timedelta(minutes=1),
        now=now,
    )
    environment = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=project_id,
        definition=Environment(definition_id, project_id, EnvironmentName("preview")),
        owner_id=user_id,
        source_repository_id=repository_id,
        source_revision=build.source_revision,
        build_id=build.id,
        resources=(),
        deployments=(),
        now=now,
        expires_at=now + timedelta(hours=1),
    ).start_build(generation=1, now=now + timedelta(seconds=1))
    database = async_engine_for(postgres_engine)

    async def cancel_and_read() -> tuple[Build, EnvironmentInstance]:
        async with AsyncSession(database) as session, session.begin():
            builds = SQLAlchemyBuildRepository(session)
            environments = SQLAlchemyEnvironmentInstanceRepository(session)
            await builds.add(build)
            await environments.add(environment)
            handler = DeleteEnvironmentInstanceHandler(
                environments=environments,
                builds=builds,
                resources=SQLAlchemyResourceRepository(session),
                deployments=SQLAlchemyDeploymentRepository(session),
                outbox=SQLAlchemyTransactionalOutbox(session),
            )
            await handler.execute(
                DeleteEnvironmentInstanceCommand(
                    project_id=project_id,
                    instance_id=environment.id,
                )
            )
            cancelled = await builds.get(
                project_id=project_id,
                repository_id=repository_id,
                build_id=build.id,
            )
            cleaned = await environments.get(project_id=project_id, instance_id=environment.id)
            assert cancelled is not None
            assert cleaned is not None
            return cancelled, cleaned

    cancelled, cleaned = asyncio.run(cancel_and_read())
    assert cancelled.status.value == "cancelled"
    assert cancelled.claim_token is None
    assert cleaned.status is EnvironmentInstanceStatus.DELETED


def test_environment_and_deployment_repositories_preserve_scoped_lifecycles(postgres_engine):
    user_id, project_id, definition_id, connector_id, repository_id = (uuid4() for _ in range(5))
    provider_repository_id = str(uuid4().int)
    with Session(postgres_engine) as session, session.begin():
        session.add(UserRow(id=user_id, username=f"deployment-owner-{user_id}"))
        organization_id = add_test_organization(session, user_id)
        session.add_all(
            [
                ProjectRow(
                    id=project_id,
                    organization_id=organization_id,
                    name=f"deployment-project-{project_id}",
                ),
            ]
        )
        session.flush()
        session.add(
            ProjectEnvironmentRow(
                id=definition_id,
                organization_id=organization_id,
                project_id=project_id,
                name="preview",
            )
        )
        session.add(
            SourceControlConnectionRow(
                id=connector_id,
                project_id=project_id,
                provider="github",
                account_login=f"account-{connector_id}",
                installation_id=460,
                account_id=793,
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
                provider_repository_id=provider_repository_id,
                slug="environment-test/service",
                web_url="https://github.com/environment-test/service",
                default_branch="main",
            )
        )
        session.flush()
        session.add_all(
            [
                ProjectMembershipRow(
                    user_id=user_id,
                    project_id=project_id,
                    organization_id=organization_id,
                    role="developer",
                ),
                RepositoryAccessRow(
                    project_id=project_id,
                    repository_id=repository_id,
                    user_id=user_id,
                    role="editor",
                ),
            ]
        )

    now = datetime.now(UTC)
    build_target = InfrastructureTarget(
        id="builder",
        name="Build target",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="BUILD_TARGET",
        capacity=Capacity(5, 8000, 8_000_000_000, 50_000_000_000),
    )
    build = Build.accept(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=repository_id,
        target=build_target,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=now,
    )
    build = build.start(
        generation=1,
        provider_reference="build-1",
        claim_token=uuid4(),
        claim_expires_at=now + timedelta(minutes=5),
        now=now + timedelta(seconds=1),
    )
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=build.id,
        project_id=project_id,
        repository_id=repository_id,
        source_revision=build.source_revision,
        configuration_digest=build.configuration_digest,
        architecture=build.architecture,
        registry="ghcr.io",
        image_repository="environment-test/service",
        digest="sha256:" + "c" * 64,
        created_at=now + timedelta(seconds=2),
    )
    build = build.succeed(
        generation=1,
        claim_token=build.claim_token,
        artifact=artifact,
        now=now + timedelta(seconds=3),
    )
    environment_id, deployment_id = uuid4(), uuid4()
    environment = EnvironmentInstance.request(
        instance_id=environment_id,
        project_id=project_id,
        definition=Environment(definition_id, project_id, EnvironmentName("preview")),
        owner_id=user_id,
        source_repository_id=repository_id,
        source_revision=build.source_revision,
        build_id=build.id,
        pull_request_number=27,
        resources=(),
        deployments=(),
        now=now + timedelta(seconds=4),
        expires_at=now + timedelta(hours=4),
    )
    environment = environment.start_build(generation=1, now=now + timedelta(seconds=4))
    environment = environment.confirm_build_ready(
        build_id=build.id,
        now=now + timedelta(seconds=5),
    )
    execution_target = InfrastructureTarget(
        id="runtime",
        name="Runtime target",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.CONTAINER_DEPLOYMENT}),
        available=True,
        configuration_reference="RUNTIME_TARGET",
        capacity=Capacity(5, 8000, 8_000_000_000, 50_000_000_000),
    )
    specification = DeploymentSpecification(
        service_name="service",
        dockerfile="services/api/Dockerfile",
        build_context="services/api",
        port=8000,
        health_check=ApplicationHealthCheck("/health/ready"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=2_500_000_000),
        dependencies=(),
        environment=(
            RuntimeVariable(name="DATABASE_URL", secret_reference=SecretReference(uuid4())),
        ),
        preview_enabled=True,
        preview_lifetime_hours=24,
        target_id=execution_target.id,
    )
    deployment = Deployment.request(
        deployment_id=deployment_id,
        environment_id=environment_id,
        environment_project_id=project_id,
        build=build,
        target=execution_target,
        specification=specification,
        now=now + timedelta(seconds=5),
    )
    database = async_engine_for(postgres_engine)

    async def persist() -> None:
        async with AsyncSession(database) as session, session.begin():
            builds = SQLAlchemyBuildRepository(session)
            environments = SQLAlchemyEnvironmentInstanceRepository(session)
            deployments = SQLAlchemyDeploymentRepository(session)
            await builds.add(build)
            await environments.add(environment)
            await deployments.add(deployment)
            preview_matches = await environments.preview_instances_for_pull_request(
                repository_id=repository_id,
                pull_request_number=27,
            )
            assert tuple(item.id for item in preview_matches) == (environment_id,)
            connected_repositories = await SQLAlchemyConnectedRepositoryRepository(
                session
            ).find_repositories_by_provider_id(provider_repository_id=provider_repository_id)
            assert tuple(item.id for item in connected_repositories) == (repository_id,)
            observed_capacity = await deployments.lock_capacity(
                target_id=execution_target.id,
                capacity=Capacity(5, 500, 2_500_000_000, 0),
            )
            assert observed_capacity.active_deployments == 1
            assert observed_capacity.active_cpu_millis == 500
            assert observed_capacity.active_memory_bytes == 2_500_000_000
            with pytest.raises(ResourceQuotaExceeded):
                observed_capacity.require_available(ApplicationResources(1, 1))

            facts_reader = SQLAlchemyAuthorizationFactsReader(
                session, SQLAlchemyIdentityUserDirectory(session)
            )
            authorization_facts = await facts_reader.read(
                subject_id=user_id,
                operation=DeleteDeploymentCommand(
                    project_id=project_id,
                    deployment_id=deployment_id,
                ),
            )
            assert authorization_facts.project_id == project_id
            assert authorization_facts.requested_project_id == project_id
            assert authorization_facts.role == "developer"
            assert authorization_facts.repository_role == "editor"
            assert authorization_facts.target_exists is True

            build_facts = await facts_reader.read(
                subject_id=user_id,
                operation=GetBuildQuery(project_id=project_id, build_id=build.id),
            )
            assert build_facts.project_id == project_id
            assert build_facts.repository_role == "editor"
            assert build_facts.target_exists is True
            cross_project_build_facts = await facts_reader.read(
                subject_id=user_id,
                operation=GetBuildQuery(project_id=uuid4(), build_id=build.id),
            )
            assert cross_project_build_facts.project_id == project_id
            assert cross_project_build_facts.requested_project_id != project_id
            assert cross_project_build_facts.repository_role == "editor"
            assert cross_project_build_facts.target_exists is True

            cross_project_facts = await facts_reader.read(
                subject_id=user_id,
                operation=DeleteDeploymentCommand(
                    project_id=uuid4(),
                    deployment_id=deployment_id,
                ),
            )
            assert cross_project_facts.project_id == project_id
            assert cross_project_facts.requested_project_id != project_id
            assert cross_project_facts.target_exists is True

            environment_state = environment.include_deployment(
                EnvironmentDependency(deployment_id, project_id, environment_id),
                now=now + timedelta(seconds=6),
            )
            assert await environments.save(environment_state)

            deployment_claim = uuid4()
            deployment_state = deployment.start(
                generation=deployment.generation,
                provider_reference="runtime-1",
                claim_token=deployment_claim,
                claim_expires_at=now + timedelta(minutes=5),
                now=now + timedelta(seconds=7),
            )
            assert await deployments.save(deployment_state)
            deployment_state = deployment_state.record_endpoint(
                generation=deployment_state.generation,
                claim_token=deployment_claim,
                endpoint=ApplicationEndpoint("https://preview.example.test", "route-1"),
                now=now + timedelta(seconds=8),
            )
            assert await deployments.save(deployment_state)
            deployment_state = deployment_state.verify_health(
                generation=deployment_state.generation,
                claim_token=deployment_claim,
                healthy=True,
                now=now + timedelta(seconds=9),
            )
            assert await deployments.save(deployment_state)
            environment_state = environment_state.confirm_deployment_ready(
                generation=environment_state.generation,
                deployment_id=deployment_id,
                project_id=project_id,
                environment_id=environment_id,
                now=now + timedelta(seconds=10),
            )
            assert await environments.save(environment_state)
            session.add(
                DeploymentExecutionLogRow(
                    deployment_id=deployment_id,
                    generation=deployment_state.generation,
                    content="application started\n",
                )
            )

        async with AsyncSession(database) as session:
            restored_environment = await SQLAlchemyEnvironmentInstanceRepository(session).get(
                project_id=project_id, instance_id=environment_id
            )
            restored_deployment = await SQLAlchemyDeploymentRepository(session).get(
                project_id=project_id, deployment_id=deployment_id
            )
            deployment_reader = SQLAlchemyDeploymentRepository(session)
            managed_result = await deployment_reader.get_result(
                project_id=project_id,
                deployment_id=deployment_id,
            )
            assert restored_environment == environment_state
            listed_environments = await SQLAlchemyEnvironmentInstanceRepository(session).list(
                project_id=project_id,
                after=None,
                limit=10,
                status=EnvironmentInstanceStatus.READY,
            )
            assert tuple(item.id for item in listed_environments) == (environment_state.id,)
            assert listed_environments[0].build_ready
            assert (
                await SQLAlchemyEnvironmentInstanceRepository(session).list(
                    project_id=uuid4(), after=None, limit=10, status=None
                )
                == ()
            )
            assert restored_deployment == deployment_state
            assert restored_deployment is not None
            assert restored_deployment.public_endpoint is not None
            assert managed_result is not None
            assert managed_result.status.value == "ready"
            assert managed_result.endpoint == "https://preview.example.test"
            assert managed_result.source_commit_sha == "a" * 40
            assert (
                await deployment_reader.get_logs(
                    project_id=project_id,
                    repository_id=repository_id,
                    deployment_id=deployment_id,
                )
                == "application started\n"
            )
            assert (
                await deployment_reader.get_logs(
                    project_id=project_id,
                    repository_id=uuid4(),
                    deployment_id=deployment_id,
                )
                is None
            )
            assert (
                await deployment_reader.get_result(
                    project_id=uuid4(),
                    deployment_id=deployment_id,
                )
                is None
            )
            assert (
                await SQLAlchemyDeploymentRepository(session).get(
                    project_id=uuid4(), deployment_id=deployment_id
                )
                is None
            )

    try:
        asyncio.run(persist())
    finally:
        asyncio.run(database.dispose())
