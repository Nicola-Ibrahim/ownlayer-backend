"""HTTP models for customer AWS connections and Terraform runs."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.infrastructure.terraform.create_terraform_stack import TerraformStackResult
from hub.application.infrastructure.terraform.request_terraform_plan import TerraformRunResult


class TerraformStackPage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    items: list[TerraformStackResult]
    next_cursor: str | None


class TerraformRunPage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    items: list[TerraformRunResult]
    next_cursor: str | None


class ConnectAwsAccountBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role_arn: str = Field(min_length=1, max_length=640)
    external_id: str = Field(min_length=16, max_length=128, repr=False)
    region: str = Field(min_length=1, max_length=40)
    state_bucket: str = Field(min_length=3, max_length=63)
    state_key_prefix: str = Field(min_length=1, max_length=500)


class CreateTerraformStackBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    connection_id: UUID
    name: str = Field(min_length=2, max_length=40)
    ssh_public_key: str = Field(min_length=32, max_length=16_384, repr=False)
    management_cidr: str = Field(min_length=9, max_length=18)
    network_cidr: str = Field(default="10.240.0.0/16", min_length=10, max_length=18)
    instance_type: str = Field(default="t3.medium", min_length=3, max_length=40)
    database_storage_gib: int = Field(default=100, ge=20, le=1000)


class ApproveTerraformPlanBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    plan_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    acknowledge_customer_cloud_costs: Literal[True]


class TerraformRunAcceptedView(TerraformRunResult):
    status_url: str
    events_url: str
