"""Authorize narrowly scoped Worker execution context reads."""

from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, SecretStr

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.infrastructure import (
    AwsCustomerConnectionRepository,
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerCredentialCipher,
    ServerCredentialCipherError,
    TerraformRunRepository,
    TerraformStackRepository,
)
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.infrastructure.aws_connection import AwsConnectionStatus
from hub.domain.infrastructure.server import CustomerServerStatus
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.infrastructure.terraform_run import TerraformRunStatus
from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
    ServerConfigurationContext,
    ServerConfigurationContextRequest,
    TerraformExecutionConfiguration,
    TerraformExecutionContext,
    TerraformExecutionContextRequest,
)


class GetHostingServerCredentialContextCommand(BaseModel, Command[HostingServerCredentialContext]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="hosting.delivery.server-credential.context", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    request: HostingServerCredentialContextRequest


@command_handler(GetHostingServerCredentialContextCommand)
class GetHostingServerCredentialContextHandler:
    def __init__(
        self,
        onboardings: ProjectOnboardingRepository,
        servers: CustomerVpsRepository,
        configurations: ServerConfigurationRepository,
        cipher: ServerCredentialCipher | None,
    ) -> None:
        self._onboardings = onboardings
        self._servers = servers
        self._configurations = configurations
        self._cipher = cipher

    async def execute(
        self, command: GetHostingServerCredentialContextCommand
    ) -> HostingServerCredentialContext:
        request = command.request
        if self._cipher is None:
            raise HubApplicationError(
                "credentials_unavailable", "Execution is unavailable", kind="unavailable"
            )
        onboarding = await self._onboardings.get_for_update(project_id=request.project_id)
        if (
            onboarding is None
            or onboarding.revision != request.onboarding_revision
            or onboarding.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURING
            or onboarding.parameters is None
            or request.server_id
            not in {
                onboarding.parameters.development_server_id,
                onboarding.parameters.production_server_id,
            }
        ):
            raise HubApplicationError(
                "hosting_delivery_obsolete", "Hosting delivery request is obsolete", kind="conflict"
            )
        operation = await self._configurations.get_latest(
            organization_id=onboarding.organization_id, server_id=request.server_id
        )
        if operation is None or operation.status is not ServerConfigurationStatus.SUCCEEDED:
            raise HubApplicationError(
                "server_runtime_not_configured", "Server runtime is not configured", kind="conflict"
            )
        record = await self._servers.get_for_update(
            organization_id=onboarding.organization_id, server_id=request.server_id
        )
        if record is None:
            raise HubApplicationError(
                "server_unavailable", "Server is unavailable", kind="conflict"
            )
        server, ciphertext, key_id = record
        if (
            server.status is not CustomerServerStatus.VERIFIED
            or server.version != request.expected_server_version
            or operation.expected_server_version != server.version
            or ciphertext is None
            or key_id is None
        ):
            raise HubApplicationError(
                "credentials_unavailable", "Server credentials are unavailable", kind="conflict"
            )
        try:
            private_key = self._cipher.decrypt(
                server_id=server.id,
                organization_id=server.organization_id,
                ciphertext=ciphertext,
                key_id=key_id,
            )
        except ServerCredentialCipherError as error:
            raise HubApplicationError(
                "credentials_unavailable", "Server credentials are unavailable", kind="conflict"
            ) from error
        return HostingServerCredentialContext(
            project_id=request.project_id,
            onboarding_revision=request.onboarding_revision,
            server_id=server.id,
            expected_server_version=server.version,
            hostname=server.hostname,
            port=server.port,
            username=server.username,
            host_key_fingerprint=server.host_key_fingerprint,
            private_key=SecretStr(private_key.value),
        )


class GetServerConfigurationContextCommand(BaseModel, Command[ServerConfigurationContext]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.configure.context", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    request: ServerConfigurationContextRequest


@command_handler(GetServerConfigurationContextCommand)
class GetServerConfigurationContextHandler:
    def __init__(
        self,
        servers: CustomerVpsRepository,
        configurations: ServerConfigurationRepository,
        cipher: ServerCredentialCipher | None,
    ) -> None:
        self._servers = servers
        self._configurations = configurations
        self._cipher = cipher

    async def execute(
        self, command: GetServerConfigurationContextCommand
    ) -> ServerConfigurationContext:
        request = command.request
        if self._cipher is None:
            raise HubApplicationError(
                "credentials_unavailable", "Execution is unavailable", kind="unavailable"
            )
        operation = await self._configurations.get_for_update(request.operation_id)
        if (
            operation is None
            or operation.dispatch_generation != request.generation
            or operation.expected_server_version != request.expected_server_version
            or operation.deadline_at != request.deadline_at
            or operation.status is not ServerConfigurationStatus.PENDING
            or operation.deadline_at <= datetime.now(UTC)
        ):
            raise HubApplicationError(
                "configuration_obsolete", "Execution request is obsolete", kind="conflict"
            )
        record = await self._servers.get_for_update(
            organization_id=operation.organization_id, server_id=operation.server_id
        )
        if record is None:
            raise HubApplicationError(
                "server_unavailable", "Server is unavailable", kind="conflict"
            )
        server, ciphertext, key_id = record
        if (
            server.version != request.expected_server_version
            or server.status is not CustomerServerStatus.VERIFIED
            or ciphertext is None
            or key_id is None
            or operation.deployment_public_key is None
        ):
            raise HubApplicationError(
                "credentials_unavailable", "Server credentials are unavailable", kind="conflict"
            )
        try:
            private_key = self._cipher.decrypt(
                server_id=server.id,
                organization_id=server.organization_id,
                ciphertext=ciphertext,
                key_id=key_id,
            )
        except ServerCredentialCipherError as error:
            raise HubApplicationError(
                "credentials_unavailable", "Server credentials are unavailable", kind="conflict"
            ) from error
        return ServerConfigurationContext(
            operation_id=operation.id,
            generation=operation.dispatch_generation,
            expected_server_version=server.version,
            server_id=server.id,
            organization_id=server.organization_id,
            hostname=server.hostname,
            port=server.port,
            username=server.username,
            host_key_fingerprint=server.host_key_fingerprint,
            management_private_key=SecretStr(private_key.value),
            deployment_public_key=operation.deployment_public_key,
        )


class GetTerraformExecutionContextCommand(BaseModel, Command[TerraformExecutionContext]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.execute.context", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    request: TerraformExecutionContextRequest


@command_handler(GetTerraformExecutionContextCommand)
class GetTerraformExecutionContextHandler:
    def __init__(
        self,
        connections: AwsCustomerConnectionRepository,
        stacks: TerraformStackRepository,
        runs: TerraformRunRepository,
    ) -> None:
        self._connections = connections
        self._stacks = stacks
        self._runs = runs

    async def execute(
        self, command: GetTerraformExecutionContextCommand
    ) -> TerraformExecutionContext:
        request = command.request
        run = await self._runs.get_for_update(request.run_id)
        if (
            run is None
            or run.dispatch_generation != request.generation
            or run.stack_revision != request.stack_revision
            or run.deadline_at != request.deadline_at
            or run.deadline_at <= datetime.now(UTC)
        ):
            raise HubApplicationError(
                "terraform_obsolete", "Execution request is obsolete", kind="conflict"
            )
        expected = (
            TerraformRunStatus.PENDING if request.stage == "plan" else TerraformRunStatus.APPROVED
        )
        if run.status is not expected:
            raise HubApplicationError(
                "terraform_stage_unavailable", "Terraform stage is unavailable", kind="conflict"
            )
        stack = await self._stacks.get_for_update(
            organization_id=run.organization_id, stack_id=run.stack_id
        )
        if (
            stack is None
            or stack.revision != run.stack_revision
            or stack.version != request.expected_stack_version
        ):
            raise HubApplicationError(
                "terraform_stack_changed", "Terraform stack changed", kind="conflict"
            )
        connection = await self._connections.get_for_update(
            organization_id=stack.organization_id, connection_id=stack.connection_id
        )
        if connection is None or connection.status is not AwsConnectionStatus.VERIFIED:
            raise HubApplicationError(
                "aws_credentials_unavailable", "AWS connection is unavailable", kind="conflict"
            )
        stack.require_connection(connection)
        if request.stage == "apply" and (run.approved_by is None or run.plan_digest is None):
            raise HubApplicationError(
                "terraform_approval_required", "Terraform approval is required", kind="conflict"
            )
        if request.stage == "apply" and (
            stack.active_run_id != run.id or stack.status.value != "applying"
        ):
            raise HubApplicationError(
                "terraform_apply_not_active", "Terraform apply is no longer active", kind="conflict"
            )
        return TerraformExecutionContext(
            run_id=run.id,
            generation=run.dispatch_generation,
            stage=request.stage,
            organization_id=run.organization_id,
            stack_id=stack.id,
            connection_id=connection.id,
            stack_revision=stack.revision,
            stack_version=stack.version,
            connection_version=connection.version,
            role_arn=connection.role_arn,
            external_id=SecretStr(connection.external_id),
            region=connection.region,
            state_bucket=connection.state_bucket,
            state_key_prefix=connection.state_key_prefix,
            stack_name=stack.name,
            blueprint=stack.blueprint,
            blueprint_version=stack.blueprint_version,
            configuration=TerraformExecutionConfiguration(
                ssh_public_key=stack.configuration.ssh_public_key,
                management_cidr=stack.configuration.management_cidr,
                network_cidr=stack.configuration.network_cidr,
                instance_type=stack.configuration.instance_type,
                database_storage_gib=stack.configuration.database_storage_gib,
            ),
            plan_digest=run.plan_digest,
            plan_storage_key=run.plan_storage_key,
            approved=run.approved_by is not None,
        )
