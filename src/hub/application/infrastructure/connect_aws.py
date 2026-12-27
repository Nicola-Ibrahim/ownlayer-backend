"""Connect and verify a customer-owned AWS role without holding a DB transaction."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.infrastructure import (
    AwsConnectionVerificationError,
    AwsConnectionVerifier,
    AwsCustomerConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.infrastructure.aws_connection import (
    AwsCustomerConnection,
)
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result


class AwsCustomerConnectionResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    connection_id: UUID
    organization_id: UUID
    account_id: str
    role_arn: str
    region: str
    state_bucket: str
    state_key_prefix: str
    verified_at: datetime
    version: int


class ConnectAwsAccountCommand(BaseModel, Command[AwsCustomerConnectionResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.aws.connect", resource="terraform_stack"
    )

    organization_id: UUID
    role_arn: str = Field(min_length=1, max_length=640)
    external_id: str = Field(min_length=16, max_length=128, repr=False)
    region: str = Field(min_length=1, max_length=40)
    state_bucket: str = Field(min_length=3, max_length=63)
    state_key_prefix: str = Field(min_length=1, max_length=500)


@command_handler(ConnectAwsAccountCommand, staged=True, persists_result=True)
class ConnectAwsAccountHandler:
    def __init__(
        self,
        connections: AwsCustomerConnectionRepository,
        verifier: AwsConnectionVerifier,
    ) -> None:
        self._connections = connections
        self._verifier = verifier

    async def prepare(
        self, command: ConnectAwsAccountCommand
    ) -> DeferredExecution[tuple[AwsCustomerConnection, str]]:
        now = await self._connections.current_time()
        connection = AwsCustomerConnection.register(
            connection_id=uuid4(),
            organization_id=command.organization_id,
            role_arn=command.role_arn,
            external_id=command.external_id,
            region=command.region,
            state_bucket=command.state_bucket,
            state_key_prefix=command.state_key_prefix,
            now=now,
        )
        verifier = self._verifier

        async def invoke() -> tuple[AwsCustomerConnection, str]:
            try:
                account_id = await verifier.verify(connection)
                return connection, account_id
            except AwsConnectionVerificationError as error:
                raise HubApplicationError(
                    "aws_connection_verification_failed",
                    "AWS role or Terraform state bucket verification failed",
                    kind="unavailable",
                ) from error

        return invoke

    async def persist(
        self,
        command: ConnectAwsAccountCommand,
        provider_result: tuple[AwsCustomerConnection, str],
    ) -> Result[AwsCustomerConnectionResult]:
        connection, account_id = provider_result
        if connection.organization_id != command.organization_id:
            raise HubApplicationError(
                "aws_connection_verification_failed",
                "AWS connection verification did not match the requested organization",
                kind="conflict",
            )
        now = await self._connections.current_time()
        try:
            verified_connection = connection.verify(account_id=account_id, now=now)
        except DomainError as error:
            raise HubApplicationError(
                "aws_connection_verification_failed",
                "AWS connection verification did not match the requested organization",
                kind="conflict",
            ) from error
        if not await self._connections.add(verified_connection):
            raise HubApplicationError(
                "aws_connection_conflict",
                "AWS connection could not be saved",
                kind="conflict",
            )
        verified_at = verified_connection.verified_at
        if verified_at is None:
            raise HubApplicationError(
                "aws_connection_verification_failed",
                "AWS connection did not reach a verified state",
                kind="conflict",
            )
        return Result.ok(
            AwsCustomerConnectionResult(
                connection_id=verified_connection.id,
                organization_id=verified_connection.organization_id,
                account_id=account_id,
                role_arn=verified_connection.role_arn,
                region=verified_connection.region,
                state_bucket=verified_connection.state_bucket,
                state_key_prefix=verified_connection.state_key_prefix,
                verified_at=verified_at,
                version=verified_connection.version,
            )
        )
