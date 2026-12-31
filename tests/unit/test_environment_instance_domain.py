from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
    RuntimeVariable,
)
from hub.domain.environments.instance import (
    EnvironmentDependency,
    EnvironmentInstance,
    EnvironmentInstanceStatus,
)
from hub.domain.errors import DomainError, TransitionViolation
from hub.domain.projects.environment import Environment, EnvironmentLifetime, EnvironmentName
from hub.infra.persistence.environments.mapping import (
    apply_environment_instance_state,
    environment_instance_associations,
    environment_instance_from_rows,
    environment_instance_row_from_state,
)

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)


def requested(
    *,
    resource_ids: list[UUID] | None = None,
    deployment_ids: list[UUID] | None = None,
    pull_request_number: int | None = None,
) -> EnvironmentInstance:
    project_id = uuid4()
    instance_id = uuid4()
    definition = Environment(uuid4(), project_id, EnvironmentName("preview"))
    return EnvironmentInstance.request(
        instance_id=instance_id,
        project_id=project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=uuid4(),
        source_revision=SourceRevision("a" * 40),
        build_id=uuid4() if pull_request_number is not None else None,
        pull_request_number=pull_request_number,
        resources=tuple(
            EnvironmentDependency(value, project_id, instance_id)
            for value in (resource_ids if resource_ids is not None else (uuid4(),))
        ),
        deployments=tuple(
            EnvironmentDependency(value, project_id, instance_id)
            for value in (deployment_ids if deployment_ids is not None else (uuid4(),))
        ),
        now=NOW,
        expires_at=NOW + timedelta(hours=4),
    )


def test_request_enforces_project_scope_and_lifetime_policy() -> None:
    project_id = uuid4()
    with pytest.raises(DomainError, match="definition must belong"):
        EnvironmentInstance.request(
            instance_id=uuid4(),
            project_id=project_id,
            definition=Environment(uuid4(), uuid4(), EnvironmentName("preview")),
            owner_id=uuid4(),
            source_repository_id=None,
            source_revision=None,
            resources=(),
            deployments=(),
            now=NOW,
            expires_at=NOW + timedelta(hours=4),
        )
    persistent_definition = Environment(
        uuid4(), project_id, EnvironmentName("production"), None, EnvironmentLifetime.PERSISTENT
    )
    with pytest.raises(DomainError, match="Persistent environments"):
        EnvironmentInstance.request(
            instance_id=uuid4(),
            project_id=project_id,
            definition=persistent_definition,
            owner_id=uuid4(),
            source_repository_id=None,
            source_revision=None,
            resources=(),
            deployments=(),
            now=NOW,
            expires_at=NOW + timedelta(hours=4),
        )
    constrained_definition = Environment(
        uuid4(), project_id, EnvironmentName("preview"), maximum_lifetime_seconds=10_800
    )
    with pytest.raises(DomainError, match="exceeds the project policy"):
        EnvironmentInstance.request(
            instance_id=uuid4(),
            project_id=project_id,
            definition=constrained_definition,
            owner_id=uuid4(),
            source_repository_id=None,
            source_revision=None,
            resources=(),
            deployments=(),
            now=NOW,
            expires_at=NOW + timedelta(hours=4),
        )


def test_environment_becomes_ready_only_after_every_dependency_is_confirmed_in_scope() -> None:
    resource_id, deployment_id = uuid4(), uuid4()
    environment = requested(resource_ids=[resource_id], deployment_ids=[deployment_id])
    preparing = environment.start_preparation(generation=1, now=NOW + timedelta(seconds=1))

    with pytest.raises(TransitionViolation, match="outside its scope"):
        preparing.confirm_resource_ready(
            generation=1,
            resource_id=resource_id,
            project_id=uuid4(),
            environment_id=preparing.id,
            now=NOW + timedelta(seconds=2),
        )

    partially_ready = preparing.confirm_resource_ready(
        generation=1,
        resource_id=resource_id,
        project_id=preparing.project_id,
        environment_id=preparing.id,
        now=NOW + timedelta(seconds=2),
    )
    assert partially_ready.status is EnvironmentInstanceStatus.PREPARING
    assert (
        partially_ready.confirm_resource_ready(
            generation=1,
            resource_id=resource_id,
            project_id=preparing.project_id,
            environment_id=preparing.id,
            now=NOW + timedelta(seconds=2),
        )
        == partially_ready
    )
    ready = partially_ready.confirm_deployment_ready(
        generation=1,
        deployment_id=deployment_id,
        project_id=preparing.project_id,
        environment_id=preparing.id,
        now=NOW + timedelta(seconds=3),
    )
    assert ready.status is EnvironmentInstanceStatus.READY


def test_preview_build_can_finish_from_requested_state_and_cannot_start_after_expiry() -> None:
    build_id = uuid4()
    project_id = uuid4()
    instance = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=project_id,
        definition=Environment(uuid4(), project_id, EnvironmentName("preview")),
        owner_id=uuid4(),
        source_repository_id=uuid4(),
        source_revision=SourceRevision("a" * 40),
        build_id=build_id,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=1),
    )
    completed = instance.confirm_build_ready(build_id=build_id, now=NOW + timedelta(seconds=1))
    assert completed.status is EnvironmentInstanceStatus.READY
    assert completed.build_ready

    building = instance.start_build(generation=1, now=NOW + timedelta(seconds=1))
    assert building.status is EnvironmentInstanceStatus.BUILDING
    prepared = building.confirm_build_ready(build_id=build_id, now=NOW + timedelta(seconds=2))
    assert prepared.status is EnvironmentInstanceStatus.READY
    assert prepared.build_ready
    with pytest.raises(TransitionViolation, match="inactive environment"):
        building.start_build(generation=1, now=NOW + timedelta(hours=1))


def test_build_only_preview_waits_for_resources_then_becomes_ready() -> None:
    project_id, instance_id, resource_id, build_id = uuid4(), uuid4(), uuid4(), uuid4()
    instance = EnvironmentInstance.request(
        instance_id=instance_id,
        project_id=project_id,
        definition=Environment(uuid4(), project_id, EnvironmentName("preview")),
        owner_id=uuid4(),
        source_repository_id=uuid4(),
        source_revision=SourceRevision("a" * 40),
        build_id=build_id,
        resources=(EnvironmentDependency(resource_id, project_id, instance_id),),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=1),
    )
    building = instance.start_build(generation=1, now=NOW + timedelta(seconds=1))
    ready_resource = building.confirm_resource_ready(
        generation=1,
        resource_id=resource_id,
        project_id=project_id,
        environment_id=instance_id,
        now=NOW + timedelta(seconds=2),
    )
    assert ready_resource.status is EnvironmentInstanceStatus.BUILDING

    ready = ready_resource.confirm_build_ready(
        build_id=build_id,
        now=NOW + timedelta(seconds=3),
    )

    assert ready.status is EnvironmentInstanceStatus.READY
    assert ready.ready_resource_ids == frozenset({resource_id})
    assert not ready.deployment_ids


def test_resource_can_become_ready_while_preview_build_is_queued() -> None:
    project_id = uuid4()
    instance_id = uuid4()
    resource_id = uuid4()
    build_id = uuid4()
    instance = EnvironmentInstance.request(
        instance_id=instance_id,
        project_id=project_id,
        definition=Environment(uuid4(), project_id, EnvironmentName("preview")),
        owner_id=uuid4(),
        source_repository_id=uuid4(),
        source_revision=SourceRevision("a" * 40),
        build_id=build_id,
        resources=(EnvironmentDependency(resource_id, project_id, instance_id),),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=1),
    )

    ready_resource = instance.confirm_resource_ready(
        generation=instance.generation,
        resource_id=resource_id,
        project_id=project_id,
        environment_id=instance_id,
        now=NOW + timedelta(seconds=1),
    )

    assert ready_resource.ready_resource_ids == frozenset({resource_id})
    assert ready_resource.status is EnvironmentInstanceStatus.REQUESTED


def test_dependencies_can_be_added_only_before_preparation_and_must_match_instance_scope():
    environment = requested(resource_ids=[], deployment_ids=[])
    resource_id = uuid4()
    resource = EnvironmentDependency(resource_id, environment.project_id, environment.id)
    added = environment.include_resource(resource, now=NOW + timedelta(seconds=1))
    assert added.resource_ids == (resource_id,)
    assert added.version == environment.version + 1
    assert added.include_resource(resource, now=NOW + timedelta(seconds=1)) == added

    with pytest.raises(DomainError, match="belong to this project and instance"):
        environment.include_deployment(
            EnvironmentDependency(uuid4(), uuid4(), environment.id), now=NOW
        )
    preparing = added.start_preparation(generation=1, now=NOW + timedelta(seconds=1))
    with pytest.raises(TransitionViolation, match="accepting environment"):
        preparing.include_resource(
            EnvironmentDependency(uuid4(), environment.project_id, environment.id),
            now=NOW + timedelta(seconds=2),
        )


def test_expired_environment_rejects_new_dependencies():
    environment = requested(resource_ids=[], deployment_ids=[])
    deployment = EnvironmentDependency(uuid4(), environment.project_id, environment.id)

    with pytest.raises(TransitionViolation, match="inactive environment"):
        environment.include_deployment(deployment, now=environment.expires_at)


def test_preview_environment_rejects_deployment_until_its_build_is_ready():
    environment = requested(resource_ids=[], deployment_ids=[], pull_request_number=12)
    deployment = EnvironmentDependency(uuid4(), environment.project_id, environment.id)

    with pytest.raises(TransitionViolation, match="before its build"):
        environment.include_deployment(deployment, now=NOW + timedelta(seconds=1))


def test_expiration_starts_generation_fenced_cleanup_and_deleted_requires_all_absences() -> None:
    resource_id, deployment_id = uuid4(), uuid4()
    environment = requested(resource_ids=[resource_id], deployment_ids=[deployment_id])
    with pytest.raises(TransitionViolation, match="has not reached"):
        environment.expire(now=NOW + timedelta(hours=1))

    deleting = environment.expire(now=NOW + timedelta(hours=4))
    assert deleting.status is EnvironmentInstanceStatus.DELETING
    assert deleting.generation == 2
    still_deleting = deleting.confirm_resource_cleanup(
        generation=2,
        resource_id=resource_id,
        project_id=deleting.project_id,
        environment_id=deleting.id,
        absent=False,
        now=NOW + timedelta(hours=4, seconds=1),
    )
    assert still_deleting == deleting

    partially_cleaned = deleting.confirm_resource_cleanup(
        generation=2,
        resource_id=resource_id,
        project_id=deleting.project_id,
        environment_id=deleting.id,
        absent=True,
        now=NOW + timedelta(hours=4, seconds=2),
    )
    assert partially_cleaned.status is EnvironmentInstanceStatus.DELETING
    deleted = partially_cleaned.confirm_deployment_cleanup(
        generation=2,
        deployment_id=deployment_id,
        project_id=deleting.project_id,
        environment_id=deleting.id,
        absent=True,
        now=NOW + timedelta(hours=4, seconds=3),
    )
    assert deleted.status is EnvironmentInstanceStatus.DELETED
    assert (
        deleted.confirm_deployment_cleanup(
            generation=2,
            deployment_id=deployment_id,
            project_id=deleting.project_id,
            environment_id=deleting.id,
            absent=True,
            now=NOW + timedelta(hours=4, seconds=4),
        )
        == deleted
    )


def test_environment_lifecycle_rejects_empty_or_conflicting_cleanup_state() -> None:
    resource_id = uuid4()
    environment = requested(resource_ids=[resource_id], deployment_ids=[])
    deleting = environment.request_cleanup(now=NOW + timedelta(seconds=1))

    with pytest.raises(DomainError, match="requires pending work"):
        replace(
            deleting,
            pending_resource_cleanup_ids=frozenset(),
            pending_deployment_cleanup_ids=frozenset(),
        )

    with pytest.raises(DomainError, match="ready and pending cleanup"):
        replace(deleting, ready_resource_ids=frozenset({resource_id}))


def test_deleting_environment_cannot_keep_a_ready_child_while_other_cleanup_is_pending() -> None:
    ready_id, pending_id = uuid4(), uuid4()
    environment = requested(resource_ids=[ready_id, pending_id], deployment_ids=[])
    deleting = environment.request_cleanup(now=NOW + timedelta(seconds=1))

    with pytest.raises(DomainError, match="awaiting cleanup requires pending work"):
        replace(
            deleting,
            ready_resource_ids=frozenset({ready_id}),
            pending_resource_cleanup_ids=frozenset({pending_id}),
        )


def test_deleted_environment_cannot_retain_a_failure_code() -> None:
    environment = requested(resource_ids=[], deployment_ids=[])
    deleted = environment.request_cleanup(now=NOW + timedelta(seconds=1))

    with pytest.raises(DomainError, match="deleted only after all cleanup is confirmed"):
        replace(deleted, failure_code="cleanup_failed")


def test_expired_environment_cannot_report_failure_instead_of_cleanup() -> None:
    environment = requested()
    with pytest.raises(TransitionViolation, match="must enter cleanup"):
        environment.fail(
            generation=1,
            failure_code="late_provider_failure",
            now=NOW + timedelta(hours=4),
        )


def test_source_revision_and_repository_must_be_declared_together() -> None:
    project_id = uuid4()
    with pytest.raises(DomainError, match="must be supplied together"):
        EnvironmentInstance.request(
            instance_id=uuid4(),
            project_id=project_id,
            definition=Environment(uuid4(), project_id, EnvironmentName("preview")),
            owner_id=uuid4(),
            source_repository_id=uuid4(),
            source_revision=None,
            resources=(),
            deployments=(),
            now=NOW,
            expires_at=NOW + timedelta(hours=1),
        )


def test_dependency_must_be_scoped_to_the_project_and_instance() -> None:
    project_id, instance_id = uuid4(), uuid4()
    with pytest.raises(DomainError, match="must belong to this project and instance"):
        EnvironmentInstance.request(
            instance_id=instance_id,
            project_id=project_id,
            definition=Environment(uuid4(), project_id, EnvironmentName("preview")),
            owner_id=uuid4(),
            source_repository_id=None,
            source_revision=None,
            resources=(EnvironmentDependency(uuid4(), uuid4(), instance_id),),
            deployments=(),
            now=NOW,
            expires_at=NOW + timedelta(hours=1),
        )


def test_environment_instance_persistence_mapping_roundtrips_readiness_and_cleanup_facts():
    resource_id, deployment_id = uuid4(), uuid4()
    preparing = requested(resource_ids=[resource_id], deployment_ids=[deployment_id])
    preparing = preparing.start_preparation(generation=1, now=NOW + timedelta(seconds=1))
    preparing = preparing.confirm_resource_ready(
        generation=1,
        resource_id=resource_id,
        project_id=preparing.project_id,
        environment_id=preparing.id,
        now=NOW + timedelta(seconds=2),
    )
    deleting = preparing.request_cleanup(now=NOW + timedelta(seconds=3))
    resource_links, deployment_links = environment_instance_associations(deleting)

    restored = environment_instance_from_rows(
        environment_instance_row_from_state(deleting), resource_links, deployment_links
    )

    assert restored == deleting


def test_environment_instance_state_mapping_updates_existing_row_fields() -> None:
    instance = requested()
    started = instance.start_preparation(generation=1, now=NOW + timedelta(seconds=1))
    row = environment_instance_row_from_state(instance)

    apply_environment_instance_state(started, row)

    resources, deployments = environment_instance_associations(started)
    assert environment_instance_from_rows(row, resources, deployments) == started


def test_preview_pull_request_identity_survives_environment_persistence_mapping() -> None:
    instance = requested(pull_request_number=73)

    restored = environment_instance_from_rows(environment_instance_row_from_state(instance), (), ())

    assert restored.pull_request_number == 73


def test_preview_deployment_specification_survives_environment_persistence_mapping():
    instance = requested(pull_request_number=73)
    specification = DeploymentSpecification(
        service_name="service",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health/ready"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=536870912),
        dependencies=(),
        environment=(RuntimeVariable(name="LOG_LEVEL", public_value="info"),),
        preview_enabled=True,
        preview_lifetime_hours=4,
        target_id="runtime-target",
    )
    configured = replace(instance, deployment_specification=specification)

    resource_links, deployment_links = environment_instance_associations(configured)
    restored = environment_instance_from_rows(
        environment_instance_row_from_state(configured), resource_links, deployment_links
    )

    assert restored == configured
