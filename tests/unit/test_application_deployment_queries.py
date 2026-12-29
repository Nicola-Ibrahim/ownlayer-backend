import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from hub.application.delivery.deployments.get_application_deployment import (
    GetApplicationDeploymentHandler,
    GetApplicationDeploymentQuery,
    GetApplicationDeploymentResult,
)
from hub.application.delivery.deployments.list_application_deployments import (
    ListApplicationDeploymentsHandler,
    ListApplicationDeploymentsQuery,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import ApplicationDeploymentStatus


def result(*, endpoint: str | None = None) -> GetApplicationDeploymentResult:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    return GetApplicationDeploymentResult(
        id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        environment_id=uuid4(),
        build_id=uuid4(),
        source_commit_sha="a" * 40,
        status=ApplicationDeploymentStatus.READY
        if endpoint
        else ApplicationDeploymentStatus.DEPLOYING,
        generation=1,
        attempts=1,
        created_at=now,
        started_at=now,
        ready_at=now if endpoint else None,
        completed_at=None,
        endpoint=endpoint,
        failure_code=None,
    )


class DeploymentRepositoryStub:
    def __init__(self, value: GetApplicationDeploymentResult | None) -> None:
        self.value = value
        self.calls = []

    async def get_result(self, **kwargs):
        self.calls.append(("get", kwargs))
        return self.value

    async def list_results(self, **kwargs):
        self.calls.append(("list", kwargs))
        return (self.value,) if self.value is not None else ()


def test_get_deployment_uses_project_scoped_read():
    deployment = result(endpoint="https://preview.example.test")
    reader = DeploymentRepositoryStub(deployment)
    handler = GetApplicationDeploymentHandler(reader)
    query = GetApplicationDeploymentQuery(
        project_id=deployment.project_id,
        deployment_id=deployment.id,
    )

    observed = asyncio.run(handler.execute(query))

    assert observed == deployment
    assert reader.calls == [
        (
            "get",
            {
                "project_id": deployment.project_id,
                "deployment_id": deployment.id,
            },
        )
    ]


def test_managed_deployment_list_is_scoped_and_limited():
    deployment = result()
    reader = DeploymentRepositoryStub(deployment)
    handler = ListApplicationDeploymentsHandler(reader)
    query = ListApplicationDeploymentsQuery(
        project_id=deployment.project_id,
        repository_id=deployment.repository_id,
        limit=12,
    )

    observed = asyncio.run(handler.execute(query))

    assert observed.items == (deployment,)
    assert reader.calls == [
        (
            "list",
            {
                "project_id": deployment.project_id,
                "repository_id": deployment.repository_id,
                "after": None,
                "limit": 13,
            },
        )
    ]
    assert observed.has_more is False


def test_managed_deployment_list_passes_a_compound_cursor_to_the_reader():
    deployment = result()
    reader = DeploymentRepositoryStub(deployment)
    cursor = (deployment.created_at, uuid4())

    observed = asyncio.run(
        ListApplicationDeploymentsHandler(reader).execute(
            ListApplicationDeploymentsQuery(
                project_id=deployment.project_id,
                repository_id=deployment.repository_id,
                limit=12,
                after=cursor,
            )
        )
    )

    assert observed.has_more is False
    assert reader.calls == [
        (
            "list",
            {
                "project_id": deployment.project_id,
                "repository_id": deployment.repository_id,
                "after": cursor,
                "limit": 13,
            },
        )
    ]


def test_get_deployment_returns_not_found_for_other_project():
    deployment = result()
    reader = DeploymentRepositoryStub(None)
    handler = GetApplicationDeploymentHandler(reader)
    query = GetApplicationDeploymentQuery(
        project_id=uuid4(),
        deployment_id=deployment.id,
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.execute(query))

    assert error.value.kind == "not_found"
