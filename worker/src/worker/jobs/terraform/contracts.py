"""Worker-owned Terraform execution inputs, observations, and persistence ports."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from uuid import UUID

from ownlayer_contracts.infrastructure import (
    TerraformExecutionCommand,
    TerraformExecutionContext,
)
from worker.jobs.servers.contracts import InfrastructureClaim

TERRAFORM_CLAIM_DURATION_SECONDS = 100 * 60


@dataclass(frozen=True, slots=True)
class TerraformWorkerConfiguration:
    ssh_public_key: str
    management_cidr: str
    network_cidr: str
    instance_type: str
    database_storage_gib: int


@dataclass(frozen=True, slots=True)
class TerraformWorkerConnection:
    id: UUID
    organization_id: UUID
    role_arn: str
    external_id: str
    region: str
    state_bucket: str
    state_key_prefix: str
    version: int


@dataclass(frozen=True, slots=True)
class TerraformWorkerStack:
    id: UUID
    organization_id: UUID
    name: str
    blueprint: str
    blueprint_version: str
    revision: int
    configuration: TerraformWorkerConfiguration


@dataclass(frozen=True, slots=True)
class TerraformWorkerRun:
    id: UUID
    organization_id: UUID
    stack_id: UUID
    stack_revision: int
    plan_digest: str | None
    plan_storage_key: str | None


@dataclass(frozen=True, slots=True)
class TerraformPlanArtifact:
    storage_key: str
    digest: str
    summary: tuple[str, ...]


class TerraformExecutorError(Exception):
    """Safe infrastructure execution failure with a stable error code."""

    def __init__(self, error_code: str) -> None:
        if not error_code or not error_code.replace("_", "").isalnum():
            raise ValueError("Terraform execution error code is invalid")
        super().__init__(error_code)
        self.error_code = error_code


class TerraformContextReader(ABC):
    @abstractmethod
    async def get(self, command: TerraformExecutionCommand) -> TerraformExecutionContext: ...


class TerraformExecution(ABC):
    @abstractmethod
    async def accept(
        self, command: TerraformExecutionCommand, connection_version: int
    ) -> bool | None: ...

    @abstractmethod
    async def claim(self, command: TerraformExecutionCommand) -> InfrastructureClaim | None: ...

    @abstractmethod
    async def finish(
        self,
        claim: InfrastructureClaim,
        *,
        outcome: str,
        result: dict[str, object] | None = None,
        error_code: str | None = None,
    ) -> bool: ...

    @abstractmethod
    async def recover_due(self, *, limit: int = 100) -> int: ...


class TerraformExecutor(ABC):
    @abstractmethod
    async def plan(
        self,
        connection: TerraformWorkerConnection,
        stack: TerraformWorkerStack,
        run: TerraformWorkerRun,
    ) -> TerraformPlanArtifact: ...

    @abstractmethod
    async def apply(
        self,
        connection: TerraformWorkerConnection,
        stack: TerraformWorkerStack,
        run: TerraformWorkerRun,
    ) -> dict[str, str]: ...


def terraform_worker_inputs(
    context: TerraformExecutionContext,
) -> tuple[TerraformWorkerConnection, TerraformWorkerStack, TerraformWorkerRun]:
    configuration = TerraformWorkerConfiguration(
        ssh_public_key=context.configuration.ssh_public_key,
        management_cidr=context.configuration.management_cidr,
        network_cidr=context.configuration.network_cidr,
        instance_type=context.configuration.instance_type,
        database_storage_gib=context.configuration.database_storage_gib,
    )
    connection = TerraformWorkerConnection(
        id=context.connection_id,
        organization_id=context.organization_id,
        role_arn=context.role_arn,
        external_id=context.external_id.get_secret_value(),
        region=context.region,
        state_bucket=context.state_bucket,
        state_key_prefix=context.state_key_prefix,
        version=context.connection_version,
    )
    stack = TerraformWorkerStack(
        id=context.stack_id,
        organization_id=context.organization_id,
        name=context.stack_name,
        blueprint=context.blueprint,
        blueprint_version=context.blueprint_version,
        revision=context.stack_revision,
        configuration=configuration,
    )
    run = TerraformWorkerRun(
        id=context.run_id,
        organization_id=context.organization_id,
        stack_id=context.stack_id,
        stack_revision=context.stack_revision,
        plan_digest=context.plan_digest,
        plan_storage_key=context.plan_storage_key,
    )
    return connection, stack, run
