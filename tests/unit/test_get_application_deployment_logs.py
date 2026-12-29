import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from hub.application.delivery.deployments.get_application_deployment import (
    GetApplicationDeploymentResult,
)
from hub.application.delivery.deployments.get_application_deployment_logs import (
    GetApplicationDeploymentLogsHandler,
    GetApplicationDeploymentLogsQuery,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import ApplicationDeploymentStatus


def result(project_id, repository_id, deployment_id):
    return GetApplicationDeploymentResult(
        id=deployment_id,
        project_id=project_id,
        repository_id=repository_id,
        environment_id=uuid4(),
        build_id=uuid4(),
        source_commit_sha="a" * 40,
        status=ApplicationDeploymentStatus.READY,
        generation=2,
        attempts=1,
        created_at=datetime(2026, 12, 12, tzinfo=UTC),
        started_at=datetime(2026, 12, 12, tzinfo=UTC),
        ready_at=datetime(2026, 12, 12, tzinfo=UTC),
        completed_at=None,
        endpoint="https://preview.example.test",
        failure_code=None,
    )


class ApplicationDeploymentRepository:
    def __init__(self, value):
        self.value = value
        self.request = None
        self.logs = "application started\n"
        self.log_request = None

    async def get_result(self, **kwargs):
        self.request = kwargs
        return self.value

    async def get_logs(self, **kwargs):
        self.log_request = kwargs
        return self.logs


def test_deployment_logs_resolve_repository_from_project_scoped_deployment():
    project_id, repository_id, deployment_id = uuid4(), uuid4(), uuid4()
    deployments = ApplicationDeploymentRepository(result(project_id, repository_id, deployment_id))
    handler = GetApplicationDeploymentLogsHandler(deployments)

    deployment_logs = asyncio.run(
        handler.execute(
            GetApplicationDeploymentLogsQuery(
                project_id=project_id,
                deployment_id=deployment_id,
            )
        )
    )

    assert deployments.request == {"project_id": project_id, "deployment_id": deployment_id}
    assert deployments.log_request == {
        "project_id": project_id,
        "repository_id": repository_id,
        "deployment_id": deployment_id,
    }
    assert deployment_logs.generation == 2
    assert deployment_logs.content == "application started\n"


def test_deployment_logs_hide_nonexistent_or_cross_project_deployments():
    deployments = ApplicationDeploymentRepository(None)
    handler = GetApplicationDeploymentLogsHandler(deployments)

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            handler.execute(
                GetApplicationDeploymentLogsQuery(project_id=uuid4(), deployment_id=uuid4())
            )
        )

    assert error.value.code == "deployment_not_found"
    assert deployments.log_request is None
