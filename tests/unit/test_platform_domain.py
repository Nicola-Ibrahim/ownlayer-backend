from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from hub.domain.errors import (
    DomainError,
    InvalidProjectRole,
    LeaseViolation,
    ResourceQuotaUnconfigured,
    ResourceScopeMismatch,
    TransitionViolation,
)
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.projects.membership import (
    ProjectMembership,
    ProjectMembershipPolicy,
    ProjectMembershipState,
    ProjectRole,
)
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import Capacity, ResourceAdmission
from hub.domain.resources.idempotency import IdempotencyKey
from hub.domain.resources.lease import ResourceLease
from hub.domain.resources.resource import (
    DesiredState,
    Resource,
    ResourceEndpoint,
    ResourceName,
    ResourceRevision,
    ResourceStatus,
)
from hub.domain.resources.specification import (
    DatabaseSpecification,
    ResourceSpecification,
    VirtualMachineSpecification,
)
from hub.infra.persistence.resources.mapping import (
    apply_resource_state,
    resource_from_row,
    resource_row_from_state,
)


def test_project_rejects_mutable_environment_collection() -> None:
    project_id = uuid4()
    environment = Environment(uuid4(), project_id, EnvironmentName("dev"))
    with pytest.raises(DomainError, match="immutable tuple"):
        Project(
            id=project_id,
            organization_id=UUID(int=99),
            name=ProjectName("demo"),
            environments=[environment],  # type: ignore[arg-type]
        )


def test_persistent_project_environment_owns_its_customer_server_and_domain():
    project_id = uuid4()
    environment = Environment(
        uuid4(),
        project_id,
        EnvironmentName("development"),
        None,
        EnvironmentLifetime.PERSISTENT,
    )
    server_id = uuid4()
    hosted = environment.assign_customer_server(
        server_id=server_id,
        domain=EnvironmentDomain("Development.Example.com"),
    )

    assert hosted.customer_server_id == server_id
    assert hosted.domain == EnvironmentDomain("development.example.com")
    with pytest.raises(DomainError, match="Unassign the customer server"):
        hosted.set_lifetime(EnvironmentLifetime.EPHEMERAL)
    with pytest.raises(DomainError, match="public DNS"):
        EnvironmentDomain("localhost")


def test_project_rejects_one_customer_server_assigned_to_multiple_environments():
    project_id = uuid4()
    server_id = uuid4()
    development = Environment(
        uuid4(), project_id, EnvironmentName("development"), None, EnvironmentLifetime.PERSISTENT
    ).assign_customer_server(server_id=server_id, domain=EnvironmentDomain("dev.example.com"))
    production = Environment(
        uuid4(), project_id, EnvironmentName("production"), None, EnvironmentLifetime.PERSISTENT
    ).assign_customer_server(server_id=server_id, domain=EnvironmentDomain("prod.example.com"))

    with pytest.raises(DomainError, match="only one persistent project environment"):
        Project(
            id=project_id,
            organization_id=uuid4(),
            name=ProjectName("demo"),
            environments=(development, production),
        )


@pytest.mark.parametrize("value", [None, 42, False])
def test_project_names_reject_non_string_values(value) -> None:
    with pytest.raises(DomainError):
        ProjectName(value)


def test_membership_role_change_preserves_identity_and_validates_role() -> None:
    membership = ProjectMembership(uuid4(), uuid4(), ProjectRole("developer"))
    updated = membership.change_role(ProjectRole.ADMIN)
    assert (updated.user_id, updated.project_id) == (membership.user_id, membership.project_id)
    assert updated.role.value == "admin"
    assert membership.role.value == "developer"
    assert updated.change_role(ProjectRole.ADMIN) is updated

    with pytest.raises(InvalidProjectRole):
        membership.change_role(ProjectRole("owner"))


def test_project_membership_change_preserves_admin_and_disallows_self_demotion() -> None:
    actor, member = uuid4(), uuid4()
    with pytest.raises(DomainError, match="retain at least one"):
        ProjectMembershipPolicy(1).require_membership_change(
            actor_id=actor,
            member_id=member,
            current_role=ProjectRole("admin"),
            role=None,
        )
    ProjectMembershipPolicy(2).require_membership_change(
        actor_id=actor,
        member_id=member,
        current_role=ProjectRole("admin"),
        role=None,
    )
    with pytest.raises(DomainError, match="Ask another"):
        ProjectMembershipPolicy(2).require_membership_change(
            actor_id=actor,
            member_id=actor,
            current_role=ProjectRole("admin"),
            role=ProjectRole("developer"),
        )


def test_project_membership_change_disallows_self_promotion() -> None:
    user_id = uuid4()
    with pytest.raises(DomainError, match="Ask another"):
        ProjectMembershipPolicy(0).require_membership_change(
            actor_id=user_id,
            member_id=user_id,
            current_role=None,
            role=ProjectRole("admin"),
        )


def test_project_cannot_add_a_developer_when_no_active_administrator_exists() -> None:
    with pytest.raises(DomainError, match="retain at least one administrator"):
        ProjectMembershipPolicy(0).require_membership_change(
            actor_id=uuid4(),
            member_id=uuid4(),
            current_role=None,
            role=ProjectRole.DEVELOPER,
        )


def test_project_membership_state_rejects_malformed_trusted_facts() -> None:
    with pytest.raises(DomainError):
        ProjectMembershipState(active_user=1, membership=None, active_admin_count=0)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [None, 42])
def test_resource_value_objects_reject_malformed_runtime_values(value) -> None:
    with pytest.raises(DomainError):
        ResourceName(value)
    with pytest.raises(DomainError):
        IdempotencyKey(value)
    with pytest.raises(DomainError):
        DatabaseSpecification(value, "16", "local", "small")
    with pytest.raises(DomainError):
        ResourceLease.start(value, ttl_seconds=60, max_lifetime_seconds=3600)


def test_resource_specifications_are_typed_by_resource_kind() -> None:
    with pytest.raises(DomainError, match="resource-kind"):
        ResourceSpecification("postgres", "16", "local", "small")
    with pytest.raises(DomainError, match="PostgreSQL template"):
        DatabaseSpecification("virtual-machine", "al2023", "aws-vm", "t3.small")


@pytest.mark.parametrize("version", ["latest", "16-alpine", "16/evil"])
def test_database_specification_rejects_unapproved_version_syntax(version: str) -> None:
    with pytest.raises(DomainError, match="PostgreSQL version"):
        DatabaseSpecification("postgres", version, "local", "small", 500, 512, 1024)


@pytest.mark.parametrize("version", ["AL2023", "al2023/$latest", "x" * 51])
def test_vm_specification_rejects_invalid_image_version(version: str) -> None:
    with pytest.raises(DomainError, match="Virtual-machine image"):
        VirtualMachineSpecification(
            "virtual-machine",
            version,
            "aws-vm",
            "t3.small",
            2000,
            2 * 1024**3,
            32 * 1024**3,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        )


@pytest.mark.parametrize(
    "build_specification",
    (
        lambda: DatabaseSpecification("postgres", "16", "local", "small"),
        lambda: DatabaseSpecification("postgres", "16", "local", "small", 500, 512, 0),
        lambda: VirtualMachineSpecification(
            "virtual-machine",
            "al2023",
            "aws-vm",
            "t3.small",
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        ),
    ),
)
def test_new_resource_request_requires_positive_typed_specification_capacity(
    build_specification,
) -> None:
    with pytest.raises(DomainError, match="CPU, memory, and storage|sizing"):
        Resource.request(
            resource_id=uuid4(),
            project_id=uuid4(),
            environment_id=uuid4(),
            owner_id=uuid4(),
            installation_id=uuid4(),
            name=ResourceName("resource"),
            specification=build_specification(),
            now=datetime(2026, 1, 1, tzinfo=UTC),
            ttl_seconds=60,
            max_lifetime_seconds=3600,
        )


def test_project_policy_allows_user_deactivation_only_with_another_active_admin() -> None:
    with pytest.raises(DomainError, match="retain at least one"):
        ProjectMembershipPolicy(1).require_user_deactivation(removing_admin=True)
    ProjectMembershipPolicy(2).require_user_deactivation(removing_admin=True)
    ProjectMembershipPolicy(0).require_user_deactivation(removing_admin=False)


def test_membership_policy_rejects_untyped_identities_and_roles() -> None:
    policy = ProjectMembershipPolicy(2)
    user_id = uuid4()
    with pytest.raises(DomainError, match="identities must be UUIDs"):
        policy.require_membership_change(
            actor_id="actor",  # type: ignore[arg-type]
            member_id=user_id,
            current_role=None,
            role=ProjectRole.DEVELOPER,
        )
    with pytest.raises(InvalidProjectRole):
        policy.require_membership_change(
            actor_id=uuid4(),
            member_id=user_id,
            current_role="admin",  # type: ignore[arg-type]
            role=None,
        )


def test_project_factory_builds_valid_unique_environments() -> None:
    project_id = uuid4()
    project = Project.register(
        project_id=project_id,
        organization_id=UUID(int=99),
        name=ProjectName("developers-hub"),
        environment_names=(EnvironmentName("dev"), EnvironmentName("prod")),
        environment_ids=(uuid4(), uuid4()),
    )
    assert {environment.name.value for environment in project.environments} == {"dev", "prod"}
    assert all(environment.project_id == project_id for environment in project.environments)
    assert all(
        environment.maximum_expiry(datetime(2026, 1, 1, tzinfo=UTC))
        == datetime(2026, 1, 2, tzinfo=UTC)
        for environment in project.environments
    )
    with pytest.raises(DomainError, match="unique"):
        Project.register(
            project_id=project_id,
            organization_id=UUID(int=99),
            name=ProjectName("developers-hub"),
            environment_names=(EnvironmentName("dev"), EnvironmentName("dev")),
            environment_ids=(uuid4(), uuid4()),
        )


def test_project_add_environment_preserves_persistent_lifetime_and_identity() -> None:
    project_id, organization_id, environment_id = uuid4(), uuid4(), uuid4()
    project = Project.create(
        project_id=project_id,
        organization_id=organization_id,
        name=ProjectName("demo"),
    ).add_environment(
        Environment(
            environment_id,
            project_id,
            EnvironmentName("production"),
            None,
            EnvironmentLifetime.PERSISTENT,
        )
    )
    environment = project.environments[0]
    assert environment.id == environment_id
    assert environment.lifetime is EnvironmentLifetime.PERSISTENT
    assert environment.maximum_lifetime_seconds is None


def test_environment_lifetime_policy_is_validated_and_preserves_identity() -> None:
    project_id, environment_id = uuid4(), uuid4()
    environment = Environment(environment_id, project_id, EnvironmentName("preview"))

    configured = environment.set_maximum_lifetime(7200)

    assert configured.id == environment.id
    assert configured.project_id == environment.project_id
    assert configured.maximum_lifetime_seconds == 7200
    assert configured.maximum_expiry(datetime(2026, 1, 1, tzinfo=UTC)) == datetime(
        2026, 1, 1, 2, tzinfo=UTC
    )
    with pytest.raises(DomainError, match="between 1 second and 30 days"):
        environment.set_maximum_lifetime(2_592_001)
    with pytest.raises(DomainError, match="timezone-aware"):
        environment.maximum_expiry(datetime(2026, 1, 1))


def test_persistent_environment_has_no_automatic_expiry_or_preview_lifetime() -> None:
    environment = Environment(
        uuid4(), uuid4(), EnvironmentName("production"), None, EnvironmentLifetime.PERSISTENT
    )

    with pytest.raises(DomainError, match="do not expire automatically"):
        environment.maximum_expiry(datetime(2026, 1, 1, tzinfo=UTC))
    with pytest.raises(DomainError, match="do not have an expiration policy"):
        environment.set_maximum_lifetime(3600)


def _resource(now: datetime) -> Resource:
    return Resource.request(
        resource_id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName(" feature-db "),
        specification=DatabaseSpecification(
            "postgres", "16", "local", "small", 500, 512 * 1024**2, 1024**3
        ),
        now=now,
        ttl_seconds=1800,
        max_lifetime_seconds=7200,
    )


def test_resource_request_normalizes_name_and_owns_initial_lifecycle() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)

    lifecycle = _resource(now)

    assert lifecycle.name.value == "feature-db"
    assert lifecycle.status is ResourceStatus.PENDING
    assert lifecycle.desired_state is DesiredState.RUNNING
    assert lifecycle.lease.expires_at == now + timedelta(minutes=30)


def test_resource_rejects_invalid_revision_and_untyped_lifecycle_state() -> None:
    resource = _resource(datetime(2026, 1, 1, tzinfo=UTC))
    with pytest.raises(DomainError, match="revision and generation"):
        replace(resource, revision=True)
    with pytest.raises(DomainError, match="lifecycle state"):
        replace(resource, status="ready")


def test_resource_lease_preserves_accepted_catalog_lifetime() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    resource = Resource.request(
        resource_id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("short-lived-db"),
        specification=DatabaseSpecification(
            "postgres", "16", "local", "small", 500, 512 * 1024**2, 1024**3
        ),
        now=now,
        ttl_seconds=900,
        max_lifetime_seconds=900,
    )
    assert resource.lease.expires_at == now + timedelta(seconds=900)


def test_resource_renewal_is_revision_fenced_and_deletion_is_idempotent() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    lifecycle = _resource(now)

    with pytest.raises(DomainError, match="revision"):
        lifecycle.renew(
            expected_revision=ResourceRevision(2),
            requested_expiry=now + timedelta(hours=1),
            now=now,
        )

    deleting = lifecycle.request_deletion()
    assert deleting.status is ResourceStatus.DELETING
    assert deleting.request_deletion() == deleting
    assert not lifecycle.lease_expired(now)
    assert lifecycle.requires_deletion(lifecycle.lease.expires_at)
    deleting = lifecycle.request_deletion()
    deleted_at = now + timedelta(hours=1)
    deleted = deleting.confirm_deletion(
        now=deleted_at,
        provider_absent=True,
        outstanding_provider_operations=False,
    )
    assert deleted.deleted_at == deleted_at
    reopened = deleted.reopen_cleanup()
    assert reopened.status is ResourceStatus.DELETING
    assert reopened.generation == deleted.generation + 1
    assert reopened.deleted_at is None


def test_deletion_plan_creates_reuses_and_requeues_durable_operation() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    lifecycle = _resource(now)

    deleting, operation, enqueue = lifecycle.request_deletion_operation(
        None, operation_id=uuid4(), now=now
    )
    assert enqueue
    assert operation.resource_generation == deleting.generation

    repeated, existing, enqueue = deleting.request_deletion_operation(
        operation, operation_id=uuid4(), now=now + timedelta(seconds=1)
    )
    assert not enqueue
    assert repeated == deleting
    assert existing == operation
    with pytest.raises(TransitionViolation, match="Deletion operation"):
        deleting.request_deletion_operation(
            replace(operation, resource_id=uuid4()),
            operation_id=uuid4(),
            now=now + timedelta(seconds=1),
        )

    failed = replace(operation, status="failed", completed_at=now, error_code="provider_failure")
    retried, requeued, enqueue = deleting.request_deletion_operation(
        failed, operation_id=uuid4(), now=now + timedelta(seconds=2)
    )
    assert enqueue
    assert retried == deleting
    assert requeued.status == "pending"


def test_reconciliation_work_requires_ready_lifecycle_and_requeues_completed_run() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    lifecycle = _resource(now)
    assert lifecycle.request_reconciliation(None, operation_id=uuid4(), now=now) is None

    ready = lifecycle.start_provisioning().confirm_provisioning(
        ResourceEndpoint("127.0.0.1", 5432), provider_id="docker-resource-123"
    )
    reconciled = ready.record_reconciliation(
        ResourceEndpoint("db.internal", 5432), provider_id="docker-resource-123"
    )
    assert reconciled.endpoint == ResourceEndpoint("db.internal", 5432)
    assert reconciled.provider_id == "docker-resource-123"
    with pytest.raises(DomainError, match="provider identity"):
        ready.record_reconciliation(ResourceEndpoint("db.internal", 5432), provider_id="bad id")
    requested = ready.request_reconciliation(None, operation_id=uuid4(), now=now)
    assert requested is not None
    assert requested.action == "reconcile"

    completed = replace(requested, status="succeeded", completed_at=now)
    requeued = ready.request_reconciliation(
        completed, operation_id=uuid4(), now=now + timedelta(seconds=1)
    )
    assert requeued is None
    requeued = ready.request_reconciliation(
        completed, operation_id=uuid4(), now=now + timedelta(minutes=5)
    )
    assert requeued is not None
    assert requeued.id == completed.id
    assert requeued.status == "pending"


def test_resource_provider_identity_survives_orm_mapping() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    resource = (
        _resource(now)
        .start_provisioning()
        .confirm_provisioning(
            ResourceEndpoint("db.internal", 5432), provider_id="docker-resource-123"
        )
    )
    row = resource_row_from_state(resource)

    apply_resource_state(row, resource)

    assert resource_from_row(row) == resource


def test_resource_admission_rejects_capacity_overrun() -> None:
    with pytest.raises(DomainError, match="quota"):
        Capacity(2, 500, 1024, 2048).require_available(
            Capacity(2, 1000, 2048, 4096), Capacity(1, 100, 256, 512)
        )


def test_locked_resource_admission_checks_project_and_target_capacity() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    admission = ResourceAdmission(
        project_id=uuid4(),
        environment_id=uuid4(),
        target_id="local",
        project_usage=Capacity(1, 250, 512, 1024),
        project_exists=True,
        environment_exists=True,
        environment_maximum_lifetime_seconds=7200,
        project_limit=Capacity(3, 2000, 2048, 4096),
        target_usage=Capacity(4, 1000, 2048, 4096),
        target_limit=Capacity(5, 2000, 4096, 8192),
        accepted_at=now,
    )
    requested = Resource.request(
        resource_id=uuid4(),
        project_id=admission.project_id,
        environment_id=admission.environment_id,
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("requested-db"),
        specification=DatabaseSpecification(
            "postgres", "16", admission.target_id, "small", 250, 512, 1024
        ),
        now=now,
        ttl_seconds=3600,
        max_lifetime_seconds=7200,
    )
    admitted = admission.require_admissible(requested)
    assert admitted.lease.max_lifetime_seconds == 7200
    with pytest.raises(LeaseViolation, match="maximum resource lifetime"):
        admission.require_admissible(
            Resource.request(
                resource_id=uuid4(),
                project_id=admission.project_id,
                environment_id=admission.environment_id,
                owner_id=uuid4(),
                installation_id=uuid4(),
                name=ResourceName("too-long-db"),
                specification=requested.specification,
                now=now,
                ttl_seconds=7201,
                max_lifetime_seconds=10_000,
            )
        )
    with pytest.raises(ResourceScopeMismatch):
        replace(admission, project_exists=False).require_admissible(requested)
    with pytest.raises(ResourceScopeMismatch):
        replace(admission, environment_exists=False).require_admissible(requested)
    with pytest.raises(ResourceQuotaUnconfigured):
        replace(admission, target_limit=None).require_admissible(requested)
    too_large = replace(
        requested,
        specification=DatabaseSpecification(
            "postgres", "16", admission.target_id, "large", 2000, 1, 1
        ),
    )
    with pytest.raises(DomainError, match="quota"):
        admission.require_admissible(too_large)
