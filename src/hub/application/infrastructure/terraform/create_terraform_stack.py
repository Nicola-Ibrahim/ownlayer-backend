"""Register a fixed, versioned AWS hosting stack for an organization."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.infrastructure import (
    AwsCustomerConnectionRepository,
    TerraformStackRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.infrastructure.terraform_stack import (
    AwsVpsStackConfiguration,
    TerraformStack,
    TerraformStackStatus,
)
from shared.mediator import AuthorizationMetadata, Command, command_handler


class TerraformStackResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    stack_id: UUID
    organization_id: UUID
    connection_id: UUID
    name: str
    blueprint: str
    blueprint_version: str
    status: TerraformStackStatus
    revision: int
    version: int
    created_at: datetime
    updated_at: datetime


class CreateTerraformStackCommand(BaseModel, Command[TerraformStackResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.create", resource="terraform_stack"
    )

    organization_id: UUID
    connection_id: UUID
    name: str = Field(min_length=2, max_length=40)
    ssh_public_key: str = Field(min_length=32, max_length=16_384, repr=False)
    management_cidr: str = Field(min_length=9, max_length=18)
    network_cidr: str = Field(default="10.240.0.0/16", min_length=10, max_length=18)
    instance_type: str = Field(default="t3.medium", min_length=3, max_length=40)
    database_storage_gib: int = Field(default=100, ge=20, le=1000, strict=True)


@command_handler(CreateTerraformStackCommand)
class CreateTerraformStackHandler:
    def __init__(
        self,
        connections: AwsCustomerConnectionRepository,
        stacks: TerraformStackRepository,
    ) -> None:
        self._connections = connections
        self._stacks = stacks

    async def execute(self, command: CreateTerraformStackCommand) -> TerraformStackResult:
        connection = await self._connections.get(
            organization_id=command.organization_id,
            connection_id=command.connection_id,
        )
        if connection is None:
            raise HubApplicationError("not_found", "AWS connection was not found", kind="not_found")
        now = await self._stacks.current_time()
        stack = TerraformStack.create(
            stack_id=uuid4(),
            organization_id=command.organization_id,
            connection=connection,
            name=command.name,
            configuration=AwsVpsStackConfiguration(
                ssh_public_key=command.ssh_public_key,
                management_cidr=command.management_cidr,
                network_cidr=command.network_cidr,
                instance_type=command.instance_type,
                database_storage_gib=command.database_storage_gib,
            ),
            now=now,
        )
        if not await self._stacks.add(stack):
            raise HubApplicationError(
                "terraform_stack_conflict",
                "A stack with this name already exists in the organization",
                kind="conflict",
            )
        return terraform_stack_result(stack)


def terraform_stack_result(stack: TerraformStack) -> TerraformStackResult:
    return TerraformStackResult(
        stack_id=stack.id,
        organization_id=stack.organization_id,
        connection_id=stack.connection_id,
        name=stack.name,
        blueprint=stack.blueprint,
        blueprint_version=stack.blueprint_version,
        status=stack.status,
        revision=stack.revision,
        version=stack.version,
        created_at=stack.created_at,
        updated_at=stack.updated_at,
    )
