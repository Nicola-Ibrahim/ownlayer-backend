"""Unit tests for the provisioning catalog use case."""

import asyncio
import unittest
from dataclasses import FrozenInstanceError
from uuid import UUID

from hub.application.resources.catalog import (
    ApprovedResourceCatalog,
    PostgresOption,
    ResourceSize,
    VirtualMachineOption,
)
from hub.application.resources.list_catalog import ListCatalogHandler, ListCatalogQuery
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)


class ReadCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project_id = UUID("11111111-1111-4111-8111-111111111111")

    def test_returns_disabled_option_for_authorized_project(self) -> None:
        result = asyncio.run(
            ListCatalogHandler(ApprovedResourceCatalog()).execute(
                ListCatalogQuery(project_id=self.project_id)
            )
        )

        self.assertEqual(result.project_id, self.project_id)
        self.assertEqual(len(result.templates), 1)
        self.assertFalse(result.templates[0].requestable)
        self.assertEqual(result.templates[0].unavailable_reason, "provider_not_enabled")
        self.assertEqual(
            result.message,
            "No verified provisioning provider is enabled; requests are disabled",
        )

    def test_virtual_machine_catalog_default_is_disabled_not_unimplemented(self) -> None:
        result = asyncio.run(
            ListCatalogHandler(
                ApprovedResourceCatalog(virtual_machines=(VirtualMachineOption(),))
            ).execute(ListCatalogQuery(project_id=self.project_id))
        )

        option = result.virtual_machines[0]
        self.assertFalse(option.requestable)
        self.assertEqual(option.unavailable_reason, "provider_not_enabled")

    def test_preserves_project_context(self) -> None:
        other_project = UUID("33333333-3333-4333-8333-333333333333")

        self.assertEqual(
            asyncio.run(
                ListCatalogHandler(ApprovedResourceCatalog()).execute(
                    ListCatalogQuery(project_id=other_project)
                )
            ).project_id,
            other_project,
        )

    def test_rejects_nonpositive_approved_resource_capacity(self) -> None:
        with self.assertRaises(ValueError):
            ResourceSize("small", cpu_millis=500, memory_bytes=0, storage_bytes=1024)

    def test_catalog_rejects_duplicate_resource_option_identity(self) -> None:
        option = PostgresOption(requestable=True, unavailable_reason=None)

        with self.assertRaises(ValueError):
            ApprovedResourceCatalog((option, option))

    def test_approved_catalog_configuration_is_immutable(self) -> None:
        catalog = ApprovedResourceCatalog()
        with self.assertRaises(FrozenInstanceError):
            catalog.options = ()  # type: ignore[misc]
        with self.assertRaises(TypeError):
            catalog.targets["unapproved"] = InfrastructureTarget(
                id="unapproved",
                name="Unapproved",
                provider=InfrastructureProvider.DOCKER,
                capabilities=frozenset({TargetCapability.POSTGRES_DATABASE}),
                available=True,
                configuration_reference="TEST_TARGET",
                capacity=Capacity(1, 1000, 1024**3, 1024**3),
            )
        with self.assertRaisesRegex(ValueError, "must be immutable"):
            ApprovedResourceCatalog(options=[PostgresOption()])  # type: ignore[arg-type]

    def test_requestable_option_requires_an_available_capable_target(self) -> None:
        option = PostgresOption(requestable=True, unavailable_reason=None)

        with self.assertRaisesRegex(ValueError, "matching capable target"):
            ApprovedResourceCatalog((option,))

    def test_requestable_option_requires_at_least_one_target_capacity_slot(self) -> None:
        target = InfrastructureTarget(
            id="docker-db",
            name="Docker database target",
            provider=InfrastructureProvider.DOCKER,
            capabilities=frozenset({TargetCapability.POSTGRES_DATABASE}),
            available=True,
            configuration_reference="TEST_TARGET",
            capacity=Capacity(0, 1000, 2 * 1024**3, 10 * 1024**3),
        )
        option = PostgresOption(
            target_id=target.id,
            size=ResourceSize("small", 500, 512 * 1024**2, 1024**3),
            requestable=True,
            unavailable_reason=None,
        )

        with self.assertRaisesRegex(ValueError, "matching capable target"):
            ApprovedResourceCatalog((option,), targets=(target,))

    def test_virtual_machine_option_validates_approved_image_identity(self) -> None:
        with self.assertRaises(ValueError):
            VirtualMachineOption(
                requestable=True,
                unavailable_reason=None,
                image_id=123,  # type: ignore[arg-type]
                image_owner_id="123456789012",
                network_profile_id="private",
            )

    def test_lists_and_approves_an_enabled_virtual_machine_option(self) -> None:
        target = InfrastructureTarget(
            id="aws-vm",
            name="AWS virtual machines",
            provider=InfrastructureProvider.AWS_EC2,
            capabilities=frozenset({TargetCapability.VIRTUAL_MACHINE}),
            available=True,
            configuration_reference="BACKEND_EC2_VM_*",
            capacity=Capacity(2, 4000, 4 * 1024**3, 64 * 1024**3),
        )
        option = VirtualMachineOption(
            version="al2023",
            target_id=target.id,
            size=ResourceSize("t3.small", 2000, 2 * 1024**3, 32 * 1024**3),
            requestable=True,
            unavailable_reason=None,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        )
        catalog = ApprovedResourceCatalog(targets=(target,), virtual_machines=(option,))

        result = asyncio.run(
            ListCatalogHandler(catalog).execute(ListCatalogQuery(project_id=self.project_id))
        )

        self.assertEqual(result.virtual_machines, (option,))
        self.assertIs(
            catalog.require_option(
                template_id="virtual-machine",
                version="al2023",
                target_id="aws-vm",
                size_id="t3.small",
            ),
            option,
        )
