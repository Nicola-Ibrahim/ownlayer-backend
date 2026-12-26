import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from hub.application.services.create_service import (
    CreateServiceCommand,
    CreateServiceHandler,
)
from hub.application.services.get_service import GetServiceHandler, GetServiceQuery
from hub.application.services.update_service import UpdateServiceCommand, UpdateServiceHandler
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.services.active_release import ActiveServiceRelease
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug


def specification(*, port: int = 8000) -> DeploymentSpecification:
    return DeploymentSpecification(
        service_name="api",
        dockerfile="Dockerfile",
        build_context=".",
        port=port,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=1024),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id="local",
    )


class ServiceStore:
    def __init__(self) -> None:
        self.services = {}
        self.active_releases = []

    async def get(self, *, project_id, service_id):
        service = self.services.get(service_id)
        return service if service is not None and service.project_id == project_id else None

    async def get_for_update(self, *, project_id, service_id):
        return await self.get(project_id=project_id, service_id=service_id)

    async def list(self, *, project_id, user_id, visibility, after, limit):
        return tuple(
            service for service in self.services.values() if service.project_id == project_id
        )

    async def list_active_releases(self, *, project_id, service_ids):
        return tuple(
            release
            for release in self.active_releases
            if release.project_id == project_id and release.service_id in service_ids
        )

    async def add(self, service):
        if any(
            current.project_id == service.project_id
            and current.specification.service_name == service.specification.service_name
            for current in self.services.values()
        ):
            return False
        self.services[service.id] = service
        return True

    async def save(self, service, *, expected_revision):
        current = self.services.get(service.id)
        if current is None or current.configuration_revision != expected_revision:
            return False
        self.services[service.id] = service
        return True


class IntegrationStore:
    def __init__(self, repository):
        self.repository = repository

    async def get_repository_state(self, *, project_id, repository_id):
        if self.repository.project_id == project_id and self.repository.id == repository_id:
            return self.repository
        return None


def test_create_service_persists_project_owned_connected_repository() -> None:
    project_id, repository_id = uuid4(), uuid4()
    repository = ConnectedRepository(
        id=repository_id,
        project_id=project_id,
        connection_id=uuid4(),
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("example/api"),
        web_url="https://github.com/example/api",
        default_branch="main",
    )
    store = ServiceStore()
    handler = CreateServiceHandler(store, IntegrationStore(repository))  # type: ignore[arg-type]

    result = asyncio.run(
        handler.execute(
            CreateServiceCommand(
                project_id=project_id,
                source_repository_id=repository_id,
                specification=specification(),
            )
        )
    )

    assert result.configuration_revision == 1
    assert result.project_id == project_id
    assert result.source_repository_id == repository_id
    assert asyncio.run(store.get(project_id=project_id, service_id=result.service_id)) is not None


def test_create_service_rejects_repository_from_another_project() -> None:
    project_id, repository_project_id = uuid4(), uuid4()
    repository = ConnectedRepository(
        id=uuid4(),
        project_id=repository_project_id,
        connection_id=uuid4(),
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("example/api"),
        web_url="https://github.com/example/api",
        default_branch="main",
    )
    handler = CreateServiceHandler(ServiceStore(), IntegrationStore(repository))  # type: ignore[arg-type]

    with pytest.raises(HubApplicationError, match="Connected repository was not found"):
        asyncio.run(
            handler.execute(
                CreateServiceCommand(
                    project_id=project_id,
                    source_repository_id=repository.id,
                    specification=specification(),
                )
            )
        )


def test_update_service_keeps_identity_and_increments_configuration_revision() -> None:
    project_id, repository_id = uuid4(), uuid4()
    repository = ConnectedRepository(
        id=repository_id,
        project_id=project_id,
        connection_id=uuid4(),
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("example/api"),
        web_url="https://github.com/example/api",
        default_branch="main",
    )
    store = ServiceStore()
    create = CreateServiceHandler(store, IntegrationStore(repository))  # type: ignore[arg-type]
    original = asyncio.run(
        create.execute(
            CreateServiceCommand(
                project_id=project_id,
                source_repository_id=repository_id,
                specification=specification(),
            )
        )
    )
    update = UpdateServiceHandler(store, IntegrationStore(repository))  # type: ignore[arg-type]

    revised = asyncio.run(
        update.execute(
            UpdateServiceCommand(
                project_id=project_id,
                service_id=original.service_id,
                source_repository_id=repository_id,
                specification=specification(port=8080),
            )
        )
    )

    assert revised.service_id == original.service_id
    assert revised.configuration_revision == 2
    deployment_id, environment_id = uuid4(), uuid4()
    store.active_releases.append(
        ActiveServiceRelease(
            project_id=original.project_id,
            service_id=original.service_id,
            environment_id=environment_id,
            deployment_id=deployment_id,
            activated_at=datetime.now(UTC),
            accepted_at=datetime.now(UTC),
        )
    )
    current = asyncio.run(
        GetServiceHandler(store).execute(
            GetServiceQuery(project_id=project_id, service_id=original.service_id)
        )
    )
    assert current.specification.port == 8080
    assert current.active_releases[0].environment_id == environment_id
    assert current.active_releases[0].deployment_id == deployment_id
