"""Persistence round trips preserve the kind-specific immutable resource specification."""

from datetime import UTC, datetime
from uuid import uuid4

from hub.domain.resources.resource import Resource, ResourceName
from hub.domain.resources.specification import (
    DatabaseSpecification,
    VirtualMachineSpecification,
)
from shared.infra.persistence.hub.resources.mapping import (
    resource_from_row,
    resource_row_from_state,
)


def test_vm_persistence_round_trip_keeps_the_approved_image_and_network_profile() -> None:
    now = datetime(2026, 6, 1, tzinfo=UTC)
    specification = VirtualMachineSpecification(
        "virtual-machine",
        "al2023-2026.01",
        "aws-vm",
        "t3.small",
        2000,
        2 * 1024**3,
        32 * 1024**3,
        image_id="ami-0123456789abcdef0",
        image_owner_id="123456789012",
        network_profile_id="private",
    )
    resource = Resource.request(
        resource_id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("vm"),
        specification=specification,
        now=now,
        ttl_seconds=3600,
        max_lifetime_seconds=86400,
    )

    row = resource_row_from_state(resource)
    restored = resource_from_row(row)

    assert restored.specification == specification


def test_database_persistence_round_trip_keeps_a_typed_database_specification() -> None:
    now = datetime(2026, 6, 1, tzinfo=UTC)
    specification = DatabaseSpecification("postgres", "16", "local", "small", 500, 512, 1024)
    resource = Resource.request(
        resource_id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("db"),
        specification=specification,
        now=now,
        ttl_seconds=3600,
        max_lifetime_seconds=86400,
    )

    row = resource_row_from_state(resource)
    assert row.configuration["specification_type"] == "database"
    assert resource_from_row(row).specification == specification

    legacy_row = resource_row_from_state(resource)
    legacy_configuration = dict(legacy_row.configuration)
    legacy_configuration.pop("specification_type")
    legacy_row.configuration = legacy_configuration
    assert resource_from_row(legacy_row).specification == specification
