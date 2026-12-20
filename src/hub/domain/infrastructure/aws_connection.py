"""Organization-owned AWS connection lifecycle."""

import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError

_AWS_ROLE_ARN = re.compile(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]{1,512}\Z")
_AWS_REGION = re.compile(r"[a-z]{2}(?:-gov)?-[a-z]+-[0-9]\Z")
_S3_BUCKET = re.compile(r"(?=.{3,63}\Z)(?!xn--)(?!.*\.\.)[a-z0-9][a-z0-9.-]*[a-z0-9]\Z")
_S3_KEY_PREFIX = re.compile(r"[a-zA-Z0-9!_.*'()/=-]+(?:/[a-zA-Z0-9!_.*'()/=-]+)*\Z")


def _aware(value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("AWS connection lifecycle times must be timezone-aware.")


class AwsConnectionStatus(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    DISCONNECTED = "disconnected"


@dataclass(frozen=True, slots=True)
class AwsCustomerConnection:
    """Organization-owned AWS role and customer-owned S3 state backend reference."""

    id: UUID
    organization_id: UUID
    role_arn: str
    external_id: str
    region: str
    state_bucket: str
    state_key_prefix: str
    status: AwsConnectionStatus
    created_at: datetime
    verified_at: datetime | None = None
    verified_account_id: str | None = None
    version: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID) or not isinstance(self.organization_id, UUID):
            raise DomainError("AWS connection identity is invalid.")
        if not isinstance(self.role_arn, str) or not _AWS_ROLE_ARN.fullmatch(self.role_arn):
            raise DomainError("AWS connection must use a customer IAM role ARN.")
        if not isinstance(self.external_id, str) or not 16 <= len(self.external_id) <= 128:
            raise DomainError("AWS role external ID is invalid.")
        if not _AWS_REGION.fullmatch(self.region):
            raise DomainError("AWS region is invalid.")
        if not _S3_BUCKET.fullmatch(self.state_bucket) or "." in self.state_bucket:
            raise DomainError("Terraform state bucket name is invalid.")
        if not _S3_KEY_PREFIX.fullmatch(self.state_key_prefix) or self.state_key_prefix.startswith(
            "/"
        ):
            raise DomainError("Terraform state key prefix is invalid.")
        if any(part in {".", ".."} for part in self.state_key_prefix.split("/")):
            raise DomainError("Terraform state key prefix contains an invalid path segment.")
        if not isinstance(self.status, AwsConnectionStatus):
            raise DomainError("AWS connection status is invalid.")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 0:
            raise DomainError("AWS connection version is invalid.")
        _aware(self.created_at)
        if self.verified_at is not None:
            _aware(self.verified_at)
        if self.verified_account_id is not None and not re.fullmatch(
            r"[0-9]{12}", self.verified_account_id
        ):
            raise DomainError("Verified AWS account identity is invalid.")
        if (self.status is AwsConnectionStatus.VERIFIED) != (
            self.verified_at is not None and self.verified_account_id is not None
        ):
            raise DomainError("AWS connection verification state is inconsistent.")
        if self.verified_at is not None and (
            self.verified_at < self.created_at
            or self.verified_account_id != self.role_arn.split(":")[4]
        ):
            raise DomainError("Verified AWS account facts do not match the connection.")
        if self.status is AwsConnectionStatus.DISCONNECTED and self.version < 1:
            raise DomainError("Disconnected AWS connections require a persisted transition.")

    @classmethod
    def register(
        cls,
        *,
        connection_id: UUID,
        organization_id: UUID,
        role_arn: str,
        external_id: str,
        region: str,
        state_bucket: str,
        state_key_prefix: str,
        now: datetime,
    ) -> "AwsCustomerConnection":
        _aware(now)
        return cls(
            id=connection_id,
            organization_id=organization_id,
            role_arn=role_arn,
            external_id=external_id,
            region=region,
            state_bucket=state_bucket,
            state_key_prefix=state_key_prefix.strip("/"),
            status=AwsConnectionStatus.UNVERIFIED,
            created_at=now,
        )

    def verify(self, *, account_id: str, now: datetime) -> "AwsCustomerConnection":
        if self.status is AwsConnectionStatus.DISCONNECTED:
            raise DomainError("A disconnected AWS connection cannot be verified.")
        if not re.fullmatch(r"[0-9]{12}", account_id) or account_id != self.role_arn.split(":")[4]:
            raise DomainError("AWS role belongs to a different customer account.")
        _aware(now)
        if now < self.created_at:
            raise DomainError("AWS connection cannot be verified before registration.")
        return replace(
            self,
            status=AwsConnectionStatus.VERIFIED,
            verified_at=now,
            verified_account_id=account_id,
            version=self.version + 1,
        )

    def disconnect(self) -> "AwsCustomerConnection":
        if self.status is AwsConnectionStatus.DISCONNECTED:
            return self
        return replace(
            self,
            status=AwsConnectionStatus.DISCONNECTED,
            verified_at=None,
            verified_account_id=None,
            version=self.version + 1,
        )
