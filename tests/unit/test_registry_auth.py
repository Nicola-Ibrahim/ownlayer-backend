from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta

import pytest

from worker.providers.docker.registry_auth import (
    AwsEcrRegistryAuthenticator,
    RegistryAuthenticationError,
    StaticRegistryAuthenticator,
)
from worker.providers.registration import _registry_authenticator


class EcrClientFake:
    def __init__(self, *, endpoint: str, expires_at: datetime | None = None) -> None:
        self.endpoint = endpoint
        self.expires_at = expires_at or (datetime.now(UTC) + timedelta(hours=1))
        self.requests = 0
        self.closed = False

    def get_authorization_token(self) -> dict[str, object]:
        self.requests += 1
        token = base64.b64encode(f"AWS:token-{self.requests}".encode()).decode()
        return {
            "authorizationData": [
                {
                    "proxyEndpoint": self.endpoint,
                    "authorizationToken": token,
                    "expiresAt": self.expires_at,
                }
            ]
        }

    def close(self) -> None:
        self.closed = True


def test_ecr_authenticator_fetches_fresh_credentials_for_each_operation() -> None:
    client = EcrClientFake(endpoint="https://999999999999.dkr.ecr.eu-central-1.amazonaws.com")
    authenticator = AwsEcrRegistryAuthenticator(
        client=client,
        registry="123456789012.dkr.ecr.eu-central-1.amazonaws.com",
        account_id="123456789012",
        region="eu-central-1",
    )

    first = authenticator.credentials()
    second = authenticator.credentials()

    assert first.username == "AWS"
    assert first.password == "token-1"
    assert second.password == "token-2"
    assert client.requests == 2
    assert "token-1" not in repr(first)
    authenticator.close()
    assert client.closed


@pytest.mark.parametrize(
    ("endpoint", "expires_at"),
    (
        ("https://123456789012.dkr.ecr.us-east-1.amazonaws.com", None),
        (
            "https://123456789012.dkr.ecr.eu-central-1.amazonaws.com",
            datetime.now(UTC) - timedelta(seconds=1),
        ),
    ),
)
def test_ecr_authenticator_rejects_mismatched_or_expired_authorization(
    endpoint: str, expires_at: datetime | None
) -> None:
    client = EcrClientFake(endpoint=endpoint, expires_at=expires_at)
    authenticator = AwsEcrRegistryAuthenticator(
        client=client,
        registry="123456789012.dkr.ecr.eu-central-1.amazonaws.com",
        account_id="123456789012",
        region="eu-central-1",
    )

    with pytest.raises(RegistryAuthenticationError):
        authenticator.credentials()


def test_ecr_authenticator_rejects_invalid_token_without_exposing_provider_response() -> None:
    class InvalidTokenClient(EcrClientFake):
        def get_authorization_token(self) -> dict[str, object]:
            return {
                "authorizationData": [
                    {
                        "proxyEndpoint": "https://123456789012.dkr.ecr.eu-central-1.amazonaws.com",
                        "authorizationToken": "invalid-secret-token",
                        "expiresAt": datetime.now(UTC) + timedelta(hours=1),
                    }
                ]
            }

    authenticator = AwsEcrRegistryAuthenticator(
        client=InvalidTokenClient(
            endpoint="https://123456789012.dkr.ecr.eu-central-1.amazonaws.com"
        ),
        registry="123456789012.dkr.ecr.eu-central-1.amazonaws.com",
        account_id="123456789012",
        region="eu-central-1",
    )

    with pytest.raises(RegistryAuthenticationError) as error:
        authenticator.credentials()

    assert str(error.value) == "registry_authentication_invalid"
    assert "invalid-secret-token" not in str(error.value)


def test_ecr_authenticator_rejects_invalid_registry_region() -> None:
    with pytest.raises(ValueError, match="configuration is invalid"):
        AwsEcrRegistryAuthenticator(
            client=EcrClientFake(endpoint="https://123456789012.dkr.ecr.---.amazonaws.com"),
            registry="123456789012.dkr.ecr.---.amazonaws.com",
            account_id="123456789012",
            region="---",
        )


def test_static_registry_authenticator_returns_configured_credentials() -> None:
    authenticator = StaticRegistryAuthenticator("publisher", "long-lived-secret")

    assert authenticator.credentials().username == "publisher"
    assert authenticator.credentials().password == "long-lived-secret"


def test_worker_selects_default_chain_for_ecr_and_static_auth_for_other_registries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ecr_client = EcrClientFake(endpoint="https://123456789012.dkr.ecr.eu-central-1.amazonaws.com")
    requested: list[dict[str, str]] = []

    def create_ecr_authenticator(
        cls: type[AwsEcrRegistryAuthenticator], **configuration: str
    ) -> AwsEcrRegistryAuthenticator:
        requested.append(configuration)
        return AwsEcrRegistryAuthenticator(
            client=ecr_client,
            registry=configuration["registry"],
            account_id=configuration["account_id"],
            region=configuration["region"],
        )

    monkeypatch.setattr(
        AwsEcrRegistryAuthenticator,
        "from_aws_default_chain",
        classmethod(create_ecr_authenticator),
    )
    ecr_authenticator = _registry_authenticator(
        registry="123456789012.dkr.ecr.eu-central-1.amazonaws.com",
        username=None,
        password=None,
    )
    static_authenticator = _registry_authenticator(
        registry="ghcr.io", username="publisher", password="secret"
    )

    assert requested == [
        {
            "registry": "123456789012.dkr.ecr.eu-central-1.amazonaws.com",
            "account_id": "123456789012",
            "region": "eu-central-1",
        }
    ]
    assert isinstance(ecr_authenticator, AwsEcrRegistryAuthenticator)
    assert isinstance(static_authenticator, StaticRegistryAuthenticator)
