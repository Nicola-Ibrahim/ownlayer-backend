import asyncio
import time
from collections.abc import Mapping
from uuid import uuid4

import pytest

from hub.application.infrastructure.connect_aws_account import (
    AwsCustomerConnectionResult,
    ConnectAwsAccountCommand,
    ConnectAwsAccountHandler,
)
from hub.application.interfaces.infrastructure import (
    AwsConnectionVerificationError,
)
from hub.application.interfaces.infrastructure import (
    AwsConnectionVerifier as AwsConnectionVerifierPort,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.infrastructure.aws_connection import (
    AwsCustomerConnection,
)
from hub.infra.infrastructure import aws_connection as aws_connection_module
from hub.infra.infrastructure.aws_connection import AwsCustomerAccountVerifier


class StubClient:
    def __init__(self, *, account_id: str = "123456789012", public_access: bool = True) -> None:
        self.account_id = account_id
        self.public_access = public_access
        self.calls: list[tuple[str, dict[str, object]]] = []

    def assume_role(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(("assume_role", kwargs))
        return {
            "Credentials": {
                "AccessKeyId": "temporary-access-key",
                "SecretAccessKey": "temporary-secret",
                "SessionToken": "temporary-session",
            }
        }

    def get_caller_identity(self) -> dict[str, object]:
        self.calls.append(("get_caller_identity", {}))
        return {
            "Account": self.account_id,
            "Arn": (
                f"arn:aws:sts::{self.account_id}:assumed-role/"
                "DevelopersHubCustomerInfrastructure/check"
            ),
        }

    def head_bucket(self, **kwargs: object) -> None:
        self.calls.append(("head_bucket", kwargs))

    def get_bucket_location(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(("get_bucket_location", kwargs))
        return {"LocationConstraint": "eu-central-1"}

    def get_bucket_versioning(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(("get_bucket_versioning", kwargs))
        return {"Status": "Enabled"}

    def get_public_access_block(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(("get_public_access_block", kwargs))
        value = self.public_access
        return {
            "PublicAccessBlockConfiguration": {
                "BlockPublicAcls": value,
                "IgnorePublicAcls": value,
                "BlockPublicPolicy": value,
                "RestrictPublicBuckets": value,
            }
        }

    def get_bucket_encryption(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(("get_bucket_encryption", kwargs))
        return {
            "ServerSideEncryptionConfiguration": {
                "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms"}}]
            }
        }


class StubSession:
    def __init__(self, clients: dict[str, StubClient]) -> None:
        self.clients = clients

    def client(self, name: str, **_: object) -> StubClient:
        return self.clients[name]


def connection() -> AwsCustomerConnection:
    return AwsCustomerConnection.register(
        connection_id=uuid4(),
        organization_id=uuid4(),
        role_arn="arn:aws:iam::123456789012:role/DevelopersHubCustomerInfrastructure",
        external_id="fixed-external-id-for-test-1234",
        region="eu-central-1",
        state_bucket="customer-terraform-state-123456",
        state_key_prefix="developers-hub/organization",
        now=__import__("datetime").datetime(2026, 12, 14, tzinfo=__import__("datetime").UTC),
    )


def test_verifier_assumes_customer_role_and_checks_state_bucket_controls() -> None:
    ambient_sts = StubClient()
    customer_sts = StubClient()
    s3 = StubClient()
    sessions: list[dict[str, object] | None] = []

    def factory(region: str, credentials: Mapping[str, object] | None) -> StubSession:
        assert region == "eu-central-1"
        sessions.append(None if credentials is None else dict(credentials))
        return StubSession({"sts": ambient_sts if credentials is None else customer_sts, "s3": s3})

    account_id = asyncio.run(AwsCustomerAccountVerifier(factory).verify(connection()))

    assert account_id == "123456789012"
    assert sessions == [
        None,
        {
            "aws_access_key_id": "temporary-access-key",
            "aws_secret_access_key": "temporary-secret",
            "aws_session_token": "temporary-session",
        },
    ]
    call = next(kwargs for name, kwargs in ambient_sts.calls if name == "assume_role")
    assert call["ExternalId"] == "fixed-external-id-for-test-1234"
    assert call["DurationSeconds"] == 900
    head_bucket = next(kwargs for name, kwargs in s3.calls if name == "head_bucket")
    assert head_bucket["ExpectedBucketOwner"] == "123456789012"


def test_verifier_uses_api_scoped_credentials_only_for_initial_role_assumption() -> None:
    ambient_sts = StubClient()
    customer_sts = StubClient()
    s3 = StubClient()
    sessions: list[dict[str, object] | None] = []

    def factory(region: str, credentials: Mapping[str, object] | None) -> StubSession:
        assert region == "eu-central-1"
        sessions.append(None if credentials is None else dict(credentials))
        return StubSession({"sts": ambient_sts if len(sessions) == 1 else customer_sts, "s3": s3})

    verifier = AwsCustomerAccountVerifier(
        factory,
        base_credentials={
            "aws_access_key_id": "api-verification-key",
            "aws_secret_access_key": "api-verification-secret",
        },
    )
    asyncio.run(verifier.verify(connection()))

    assert sessions[0] == {
        "aws_access_key_id": "api-verification-key",
        "aws_secret_access_key": "api-verification-secret",
    }
    assert sessions[1] == {
        "aws_access_key_id": "temporary-access-key",
        "aws_secret_access_key": "temporary-secret",
        "aws_session_token": "temporary-session",
    }


def test_verifier_fails_closed_when_bucket_controls_are_missing() -> None:
    ambient_sts = StubClient()
    customer_sts = StubClient()
    s3 = StubClient(public_access=False)

    def factory(_: str, credentials: Mapping[str, object] | None) -> StubSession:
        return StubSession({"sts": ambient_sts if credentials is None else customer_sts, "s3": s3})

    with pytest.raises(AwsConnectionVerificationError, match="public access"):
        asyncio.run(AwsCustomerAccountVerifier(factory).verify(connection()))


def test_verifier_does_not_accept_a_role_in_another_account() -> None:
    ambient_sts = StubClient()
    customer_sts = StubClient(account_id="999999999999")
    s3 = StubClient()

    def factory(_: str, credentials: Mapping[str, object] | None) -> StubSession:
        return StubSession({"sts": ambient_sts if credentials is None else customer_sts, "s3": s3})

    with pytest.raises(AwsConnectionVerificationError, match="identity does not match"):
        asyncio.run(AwsCustomerAccountVerifier(factory).verify(connection()))


def test_aws_verification_is_bounded_and_disables_sdk_retries(monkeypatch) -> None:
    assert aws_connection_module._AWS_CALL_CONFIG.retries["total_max_attempts"] == 1
    assert aws_connection_module._AWS_CALL_CONFIG.connect_timeout == 3
    assert aws_connection_module._AWS_CALL_CONFIG.read_timeout == 5

    verifier = AwsCustomerAccountVerifier()

    def slow_verification(_customer_connection: AwsCustomerConnection) -> str:
        time.sleep(0.02)
        return "123456789012"

    monkeypatch.setattr(verifier, "_verify", slow_verification)
    monkeypatch.setattr(aws_connection_module, "_AWS_VERIFICATION_TIMEOUT_SECONDS", 0.001)

    with pytest.raises(AwsConnectionVerificationError, match="timed out"):
        asyncio.run(verifier.verify(connection()))


class ConnectionRepositoryFake:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.connections: list[AwsCustomerConnection] = []

    async def add(self, customer_connection: AwsCustomerConnection) -> bool:
        self.calls.append("add")
        self.connections.append(customer_connection)
        return True


class ConnectionVerifierFake(AwsConnectionVerifierPort):
    def __init__(self, account_id: str = "123456789012") -> None:
        self.account_id = account_id
        self.calls: list[AwsCustomerConnection] = []

    async def verify(self, customer_connection: AwsCustomerConnection) -> str:
        self.calls.append(customer_connection)
        return self.account_id


def command() -> ConnectAwsAccountCommand:
    return ConnectAwsAccountCommand(
        organization_id=uuid4(),
        role_arn="arn:aws:iam::123456789012:role/DevelopersHubCustomerInfrastructure",
        external_id="fixed-external-id-for-test-1234",
        region="eu-central-1",
        state_bucket="customer-terraform-state-123456",
        state_key_prefix="developers-hub/organization",
    )


def test_connect_aws_handler_verifies_outside_persistence_and_returns_typed_result() -> None:
    access = ConnectionRepositoryFake()
    verifier = ConnectionVerifierFake()
    handler = ConnectAwsAccountHandler(access, verifier)
    request = command()

    result = asyncio.run(handler.execute(request))

    assert isinstance(result, AwsCustomerConnectionResult)
    assert result.organization_id == request.organization_id
    assert result.account_id == "123456789012"
    assert result.connection_id == access.connections[0].id
    assert access.connections[0].verified_at == result.verified_at
    assert access.calls == ["add"]
    assert verifier.calls[0].external_id == request.external_id


def test_connect_aws_handler_does_not_persist_when_role_identity_verification_fails() -> None:
    access = ConnectionRepositoryFake()
    verifier = ConnectionVerifierFake(account_id="999999999999")
    handler = ConnectAwsAccountHandler(access, verifier)

    with pytest.raises(HubApplicationError, match="did not match"):
        asyncio.run(handler.execute(command()))

    assert not access.connections
    assert access.calls == []
