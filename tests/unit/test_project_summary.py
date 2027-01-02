import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from hub.application.projects.get_project import GetProjectResult, ProjectEnvironmentResult
from hub.application.projects.get_project_summary import (
    GetProjectSummaryHandler,
    GetProjectSummaryQuery,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.services.active_release import ActiveServiceRelease
from hub.domain.services.service import Service
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class _Projects:
    def __init__(self, project: GetProjectResult | None) -> None:
        self.project = project

    async def get_project(self, project_id):
        return self.project


class _Services:
    def __init__(self, service: Service, release: ActiveServiceRelease) -> None:
        self.service = service
        self.release = release
        self.list_arguments = None

    async def list(self, **kwargs):
        self.list_arguments = kwargs
        return (self.service,)

    async def list_active_releases(self, *, project_id, service_ids):
        assert service_ids == (self.service.id,)
        return (self.release,)


class _Onboardings:
    async def get(self, *, project_id):
        return None


class _ServerConfigurations:
    async def get_latest(self, **kwargs):
        raise AssertionError("No server configuration should be read without onboarding")


def test_project_summary_composes_scoped_services_and_active_release():
    user_id = uuid4()
    project_id = uuid4()
    service_id = uuid4()
    environment_id = uuid4()
    deployment_id = uuid4()
    repository_id = uuid4()
    project = GetProjectResult(
        project_id=project_id,
        organization_id=uuid4(),
        name="example",
        environments=(
            ProjectEnvironmentResult(
                id=environment_id,
                name="production",
                lifetime="persistent",
                maximum_lifetime_seconds=None,
            ),
        ),
    )
    specification = DeploymentSpecification(
        service_name="api",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=100, memory_bytes=1024),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id="default",
    )
    service = Service(service_id, project_id, repository_id, 1, specification)
    release = ActiveServiceRelease(
        project_id,
        service_id,
        environment_id,
        deployment_id,
        datetime(2026, 1, 2, tzinfo=UTC),
        datetime(2026, 1, 1, tzinfo=UTC),
    )
    services = _Services(service, release)
    handler = GetProjectSummaryHandler(
        projects=_Projects(project),
        services=services,
        onboardings=_Onboardings(),
        server_configurations=_ServerConfigurations(),
        principal=AuthenticatedPrincipal(user_id, uuid4()),
    )

    result = asyncio.run(handler.execute(GetProjectSummaryQuery(project_id=project_id)))

    assert result.project == project
    assert result.onboarding is None
    assert result.services[0].service_id == service_id
    assert result.services[0].active_releases[0].deployment_id == deployment_id
    assert services.list_arguments == {
        "project_id": project_id,
        "user_id": user_id,
        "visibility": "assigned",
    }


def test_project_summary_stops_if_project_is_missing():
    handler = GetProjectSummaryHandler(
        projects=_Projects(None),
        services=None,
        onboardings=None,
        server_configurations=None,
        principal=AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.execute(GetProjectSummaryQuery(project_id=uuid4())))

    assert error.value.kind == "not_found"
