"""Environment-instance query handlers return project-scoped lifecycle read models."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from hub.application.environments.get_environment_instance import (
    EnvironmentInstanceResult,
    GetEnvironmentInstanceHandler,
    GetEnvironmentInstanceQuery,
)
from hub.application.environments.list_environment_instances import (
    ListEnvironmentInstancesHandler,
    ListEnvironmentInstancesQuery,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.environments.instance import EnvironmentInstance, EnvironmentInstanceStatus
from hub.domain.projects.environment import Environment, EnvironmentName
from hub.infra.persistence.environments.mapping import environment_instance_row_from_state
from hub.infra.persistence.environments.models import (
    EnvironmentInstanceDeploymentRow,
    EnvironmentInstanceResourceRow,
)
from hub.infra.persistence.environments.repository import (
    SQLAlchemyEnvironmentInstanceRepository,
    reconstruct_environment_instances,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _instance() -> EnvironmentInstance:
    project_id, instance_id, owner_id, repository_id = (uuid4() for _ in range(4))
    return EnvironmentInstance.request(
        instance_id=instance_id,
        project_id=project_id,
        definition=Environment(uuid4(), project_id, EnvironmentName("preview"), 7200),
        owner_id=owner_id,
        source_repository_id=repository_id,
        source_revision=SourceRevision("a" * 40),
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=1),
    )


def _result(instance: EnvironmentInstance) -> EnvironmentInstanceResult:
    return EnvironmentInstanceResult(
        id=instance.id,
        project_id=instance.project_id,
        definition_id=instance.definition_id,
        owner_id=instance.owner_id,
        source_repository_id=instance.source_repository_id,
        source_revision=instance.source_revision.commit_sha,
        build_id=instance.build_id,
        build_ready=instance.build_ready,
        pull_request_number=instance.pull_request_number,
        database_version=instance.database_version,
        resource_ids=instance.resource_ids,
        deployment_ids=instance.deployment_ids,
        status=instance.status,
        generation=instance.generation,
        created_at=instance.created_at,
        expires_at=instance.expires_at,
        completed_at=instance.completed_at,
        cleanup_requested_at=instance.cleanup_requested_at,
        failure_code=instance.failure_code,
    )


def test_get_environment_instance_returns_the_scoped_lifecycle_state() -> None:
    instance = _instance()

    class ConnectedRepository:
        async def get_result(self, *, project_id, instance_id):
            assert (project_id, instance_id) == (instance.project_id, instance.id)
            return _result(instance)

    result = asyncio.run(
        GetEnvironmentInstanceHandler(ConnectedRepository()).execute(
            GetEnvironmentInstanceQuery(project_id=instance.project_id, instance_id=instance.id)
        )
    )

    assert result.id == instance.id
    assert result.project_id == instance.project_id
    assert result.source_revision == "a" * 40
    assert result.status is EnvironmentInstanceStatus.REQUESTED


def test_get_environment_instance_hides_missing_or_foreign_targets() -> None:
    class ConnectedRepository:
        async def get_result(self, *, project_id, instance_id):
            return None

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            GetEnvironmentInstanceHandler(ConnectedRepository()).execute(
                GetEnvironmentInstanceQuery(project_id=uuid4(), instance_id=uuid4())
            )
        )
    assert error.value.kind == "not_found"


def test_list_environment_instances_is_scoped_bounded_and_status_filtered() -> None:
    instance = _instance()

    summary = _result(instance)

    class ConnectedRepository:
        async def list(self, **values):
            assert values == {
                "project_id": instance.project_id,
                "after": None,
                "limit": 21,
                "status": EnvironmentInstanceStatus.REQUESTED,
            }
            return (summary,)

    result = asyncio.run(
        ListEnvironmentInstancesHandler(ConnectedRepository()).execute(
            ListEnvironmentInstancesQuery(
                project_id=instance.project_id,
                after=None,
                limit=20,
                status="requested",
            )
        )
    )
    assert len(result.items) == 1
    assert result.items[0] == summary
    assert not result.has_more


def test_list_environment_instances_trims_the_overfetch_and_reports_another_page() -> None:
    summaries = tuple(_result(_instance()) for _ in range(3))

    class ConnectedRepository:
        async def list(self, **values):
            assert values["limit"] == 3
            return summaries

    result = asyncio.run(
        ListEnvironmentInstancesHandler(ConnectedRepository()).execute(
            ListEnvironmentInstancesQuery(
                project_id=summaries[0].project_id,
                after=None,
                limit=2,
                status=None,
            )
        )
    )

    assert result.items == summaries[:2]
    assert result.has_more


def test_list_environment_instances_rejects_unknown_status() -> None:
    class ConnectedRepository:
        async def list(self, **_values):
            raise AssertionError("invalid status must be rejected before persistence")

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            ListEnvironmentInstancesHandler(ConnectedRepository()).execute(
                ListEnvironmentInstancesQuery(
                    project_id=uuid4(), after=None, limit=20, status="unknown"
                )
            )
        )
    assert error.value.kind == "invalid"


def test_environment_lifetime_transition_ignores_fully_deleted_preview_history() -> None:
    session = AsyncMock()
    session.scalar.return_value = None
    repository = SQLAlchemyEnvironmentInstanceRepository(session)
    project_id, definition_id = uuid4(), uuid4()

    assert not asyncio.run(
        repository.has_instances_for_definition(project_id=project_id, definition_id=definition_id)
    )

    statement = session.scalar.await_args.args[0]
    compiled = str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "environment_instances.status != 'deleted'" in compiled


def test_environment_reconstruction_batches_association_queries() -> None:
    instances = (_instance(), _instance())
    rows = tuple(environment_instance_row_from_state(instance) for instance in instances)
    session = AsyncMock()

    async def associations(statement):
        entity = statement.column_descriptions[0]["entity"]
        if entity in (EnvironmentInstanceResourceRow, EnvironmentInstanceDeploymentRow):
            return []
        raise AssertionError(f"Unexpected environment reconstruction query: {entity}")

    session.scalars.side_effect = associations

    reconstructed = asyncio.run(reconstruct_environment_instances(session, rows))

    assert reconstructed == instances
    assert session.scalars.await_count == 2


@pytest.mark.parametrize("lookup", ("all", "pull_request"))
def test_environment_preview_collections_batch_association_queries(lookup: str) -> None:
    instances = (_instance(), _instance(), _instance())
    rows = tuple(environment_instance_row_from_state(instance) for instance in instances)
    session = AsyncMock()
    session.scalars.side_effect = (rows, (), ())
    repository = SQLAlchemyEnvironmentInstanceRepository(session)

    if lookup == "all":
        reconstructed = asyncio.run(repository.preview_instances(after=None, limit=20))
    else:
        reconstructed = asyncio.run(
            repository.preview_instances_for_pull_request(
                project_id=instances[0].project_id,
                repository_id=uuid4(),
                pull_request_number=123,
            )
        )

    assert reconstructed == instances
    assert session.scalars.await_count == 3
