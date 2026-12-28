"""PostgreSQL service persistence preserves the parent transaction on known conflicts."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_foundation_postgres import async_engine_for

from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.services.service import Service
from hub.infra.persistence.services.repository import SQLAlchemyServiceRepository
from identity.infra.persistence.models.user import UserRow
from shared.infra.persistence.hub.organizations.models import (
    OrganizationMembershipRow,
    OrganizationRow,
)
from shared.infra.persistence.hub.projects.models import ProjectRow
from shared.infra.persistence.hub.services.models import ServiceRow
from shared.infra.persistence.hub.source_control.models import (
    RepositoryRow,
    SourceControlConnectionRow,
)

pytestmark = pytest.mark.postgres


def _specification(name: str) -> DeploymentSpecification:
    return DeploymentSpecification(
        service_name=name,
        dockerfile="Dockerfile",
        build_context=".",
        port=8080,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=512 * 1024 * 1024),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id="test-runtime",
    )


def test_known_service_name_conflict_keeps_outer_transaction_usable(postgres_engine):
    user_id, organization_id, project_id, connector_id, repository_id = (uuid4() for _ in range(5))
    first_service_id, second_service_id, after_conflict_id = (uuid4() for _ in range(3))
    database = async_engine_for(postgres_engine)

    async def persist() -> None:
        async with AsyncSession(database) as session, session.begin():
            session.add(UserRow(id=user_id, username=f"service-owner-{user_id}"))
            session.add(OrganizationRow(id=organization_id, name=f"services-{organization_id}"))
            await session.flush()
            session.add(
                OrganizationMembershipRow(
                    organization_id=organization_id,
                    user_id=user_id,
                    role="owner",
                    active=True,
                )
            )
            session.add(ProjectRow(id=project_id, organization_id=organization_id, name="services"))
            await session.flush()
            session.add(
                SourceControlConnectionRow(
                    id=connector_id,
                    project_id=project_id,
                    provider="github",
                    account_login="owner",
                    installation_id=123,
                    account_id=456,
                    connected_by=user_id,
                    connected=True,
                )
            )
            await session.flush()
            session.add(
                RepositoryRow(
                    id=repository_id,
                    project_id=project_id,
                    connector_id=connector_id,
                    provider="github",
                    provider_repository_id="789",
                    slug="owner/services",
                    web_url="https://github.com/owner/services",
                    default_branch="main",
                    connected=True,
                )
            )
            await session.flush()
            session.add_all(
                (
                    ServiceRow(
                        id=first_service_id,
                        project_id=project_id,
                        repository_id=repository_id,
                        service_name="occupied",
                        configuration_revision=1,
                        specification={"service_name": "occupied"},
                    ),
                    ServiceRow(
                        id=second_service_id,
                        project_id=project_id,
                        repository_id=repository_id,
                        service_name="original",
                        configuration_revision=1,
                        specification={"service_name": "original"},
                    ),
                )
            )
            await session.flush()

            updated = Service(
                id=second_service_id,
                project_id=project_id,
                source_repository_id=repository_id,
                configuration_revision=2,
                specification=_specification("occupied"),
            )
            repository = SQLAlchemyServiceRepository(session)
            assert not await repository.save(updated, expected_revision=1)

            persisted_name = await session.scalar(
                select(ServiceRow.service_name).where(ServiceRow.id == second_service_id)
            )
            assert persisted_name == "original"
            session.add(
                ServiceRow(
                    id=after_conflict_id,
                    project_id=project_id,
                    repository_id=repository_id,
                    service_name="after-conflict",
                    configuration_revision=1,
                    specification={"service_name": "after-conflict"},
                )
            )
            await session.flush()

    try:
        asyncio.run(persist())
    finally:
        asyncio.run(database.dispose())
