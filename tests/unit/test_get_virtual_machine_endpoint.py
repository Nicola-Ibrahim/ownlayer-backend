"""Virtual-machine endpoint reads are private and readiness checked."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hub.application.resources.get_virtual_machine_endpoint import (
    GetVirtualMachineEndpointHandler,
    GetVirtualMachineEndpointQuery,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.resources.lease import ResourceLease
from hub.domain.resources.resource import (
    DesiredState,
    Resource,
    ResourceEndpoint,
    ResourceName,
    ResourceStatus,
)
from hub.domain.resources.specification import DatabaseSpecification, VirtualMachineSpecification

NOW = datetime(2026, 1, 2, tzinfo=UTC)


def resource(
    *, virtual_machine: bool = True, status: ResourceStatus = ResourceStatus.READY
) -> Resource:
    specification = (
        VirtualMachineSpecification(
            "virtual-machine",
            "al2023",
            "aws-ec2",
            "t3.small",
            2000,
            2 * 1024**3,
            32 * 1024**3,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        )
        if virtual_machine
        else DatabaseSpecification("postgres", "16", "docker", "small", 500, 512 * 1024**2, 1024**3)
    )
    return Resource(
        id=uuid4(),
        project_id=uuid4(),
        environment_id=None,
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("private-vm" if virtual_machine else "database"),
        specification=specification,
        lease=ResourceLease(NOW - timedelta(minutes=1), NOW + timedelta(hours=1), 7200),
        desired_state=DesiredState.RUNNING,
        status=status,
        revision=1,
        generation=1,
        endpoint=ResourceEndpoint("10.0.4.18", 22) if status is ResourceStatus.READY else None,
    )


class ConnectedRepository:
    def __init__(self, value: Resource) -> None:
        self.value = value

    async def get_for_update(self, **kwargs) -> Resource:
        if kwargs["project_id"] != self.value.project_id:
            raise HubApplicationError(
                "resource_not_found", "Resource was not found", kind="not_found"
            )
        assert kwargs == {
            "resource_id": self.value.id,
            "project_id": self.value.project_id,
            "shared_lock": True,
        }
        return self.value

    async def current_time(self) -> datetime:
        return NOW


def test_endpoint_is_returned_for_a_ready_vm_in_its_project() -> None:
    vm = resource()
    result = asyncio.run(
        GetVirtualMachineEndpointHandler(ConnectedRepository(vm)).execute(
            GetVirtualMachineEndpointQuery(project_id=vm.project_id, resource_id=vm.id)
        )
    )

    assert (result.host, result.port) == ("10.0.4.18", 22)
    assert result.expires_at == vm.lease.expires_at
    assert "private network route" in result.instructions
    assert "credentials" in result.instructions


def test_endpoint_read_hides_resources_outside_the_requested_project() -> None:
    vm = resource()
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            GetVirtualMachineEndpointHandler(ConnectedRepository(vm)).execute(
                GetVirtualMachineEndpointQuery(project_id=uuid4(), resource_id=vm.id)
            )
        )
    assert error.value.kind == "not_found"


def test_endpoint_read_rejects_non_vm_resources() -> None:
    database = resource(virtual_machine=False)
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            GetVirtualMachineEndpointHandler(ConnectedRepository(database)).execute(
                GetVirtualMachineEndpointQuery(
                    project_id=database.project_id, resource_id=database.id
                )
            )
        )
    assert error.value.code == "resource_type_unsupported"


def test_endpoint_read_rejects_vm_that_is_not_ready() -> None:
    vm = resource(status=ResourceStatus.PROVISIONING)
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            GetVirtualMachineEndpointHandler(ConnectedRepository(vm)).execute(
                GetVirtualMachineEndpointQuery(project_id=vm.project_id, resource_id=vm.id)
            )
        )
    assert error.value.code == "resource_not_ready"
