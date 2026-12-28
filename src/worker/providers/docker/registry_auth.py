"""Resolve short-lived or static OCI registry credentials for worker operations."""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

from botocore.config import Config  # type: ignore[import-untyped]

_ECR_REGISTRY = re.compile(
    r"(?P<account>[0-9]{12})\.dkr\.ecr\."
    r"(?P<region>[a-z0-9]+(?:-[a-z0-9]+)*-[0-9])\.amazonaws\.com(?:\.cn)?\Z"
)


def is_aws_ecr_registry(registry: str) -> bool:
    return _ECR_REGISTRY.fullmatch(registry) is not None


def aws_ecr_registry_identity(registry: str) -> tuple[str, str] | None:
    match = _ECR_REGISTRY.fullmatch(registry)
    if match is None:
        return None
    return match.group("account"), match.group("region")


@dataclass(frozen=True, slots=True)
class RegistryCredentials:
    username: str
    password: str = field(repr=False)


class RegistryAuthenticator(Protocol):
    def credentials(self) -> RegistryCredentials: ...

    def close(self) -> None: ...


class EcrClient(Protocol):
    def get_authorization_token(self) -> dict[str, Any]: ...

    def close(self) -> None: ...


class StaticRegistryAuthenticator:
    def __init__(self, username: str, password: str) -> None:
        if not username or not password:
            raise ValueError("OCI registry credentials are required")
        self._credentials = RegistryCredentials(username, password)

    def credentials(self) -> RegistryCredentials:
        return self._credentials

    def close(self) -> None:
        return


class AwsEcrRegistryAuthenticator:
    """Fetch and validate a fresh AWS ECR authorization token per registry operation."""

    def __init__(self, *, client: EcrClient, registry: str, account_id: str, region: str) -> None:
        match = _ECR_REGISTRY.fullmatch(registry)
        if match is None or match.group("account") != account_id or match.group("region") != region:
            raise ValueError("AWS ECR registry configuration is invalid")
        self._client = client
        self._registry = registry
        self._region = region
        self._china_partition = registry.endswith(".amazonaws.com.cn")

    @classmethod
    def from_aws_default_chain(
        cls, *, registry: str, account_id: str, region: str
    ) -> AwsEcrRegistryAuthenticator:
        import boto3  # type: ignore[import-untyped]

        client = boto3.Session(region_name=region).client(
            "ecr",
            config=Config(
                connect_timeout=5,
                read_timeout=15,
                retries={"mode": "standard", "total_max_attempts": 3},
            ),
        )
        return cls(client=client, registry=registry, account_id=account_id, region=region)

    def credentials(self) -> RegistryCredentials:
        try:
            response = self._client.get_authorization_token()
        except Exception as error:
            raise RegistryAuthenticationError("registry_authentication_unavailable") from error

        authorization_data = response.get("authorizationData")
        if not isinstance(authorization_data, list) or len(authorization_data) != 1:
            raise RegistryAuthenticationError("registry_authentication_invalid")
        authorization = authorization_data[0]
        if not isinstance(authorization, dict):
            raise RegistryAuthenticationError("registry_authentication_invalid")
        endpoint = authorization.get("proxyEndpoint")
        token = authorization.get("authorizationToken")
        expires_at = authorization.get("expiresAt")
        if (
            not isinstance(endpoint, str)
            or not isinstance(token, str)
            or not isinstance(expires_at, datetime)
            or expires_at.tzinfo is None
            or expires_at.utcoffset() is None
            or expires_at <= datetime.now(UTC)
        ):
            raise RegistryAuthenticationError("registry_authentication_invalid")
        parsed_endpoint = urlsplit(endpoint)
        endpoint_host = parsed_endpoint.hostname
        if endpoint_host is None:
            raise RegistryAuthenticationError("registry_endpoint_mismatch")
        endpoint_identity = aws_ecr_registry_identity(endpoint_host)
        if (
            parsed_endpoint.scheme != "https"
            or endpoint_identity is None
            or endpoint_identity[1] != self._region
            or endpoint_host.endswith(".amazonaws.com.cn") != self._china_partition
            or parsed_endpoint.path not in {"", "/"}
            or parsed_endpoint.username is not None
            or parsed_endpoint.password is not None
            or parsed_endpoint.query
            or parsed_endpoint.fragment
        ):
            raise RegistryAuthenticationError("registry_endpoint_mismatch")
        try:
            decoded = base64.b64decode(token, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise RegistryAuthenticationError("registry_authentication_invalid") from None
        username, separator, password = decoded.partition(":")
        if username != "AWS" or not separator or not password:
            raise RegistryAuthenticationError("registry_authentication_invalid")
        return RegistryCredentials(username, password)

    def close(self) -> None:
        self._client.close()


class RegistryAuthenticationError(Exception):
    """Safe authentication failure; provider response details are never exposed."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)
