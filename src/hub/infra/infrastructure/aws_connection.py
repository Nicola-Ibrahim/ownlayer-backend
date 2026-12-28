"""Verify customer AWS role delegation and Terraform state bucket controls."""

import asyncio
from collections.abc import Callable, Mapping
from typing import Any, cast

from botocore.config import Config  # type: ignore[import-untyped]

from hub.application.interfaces.infrastructure import (
    AwsConnectionVerificationError,
    AwsConnectionVerifier,
)
from hub.domain.infrastructure.aws_connection import (
    AwsCustomerConnection,
)

_AWS_CALL_CONFIG = Config(
    connect_timeout=3,
    read_timeout=5,
    retries={"mode": "standard", "total_max_attempts": 1},
)
_AWS_VERIFICATION_TIMEOUT_SECONDS = 45


class AwsCustomerAccountVerifier(AwsConnectionVerifier):
    """Use this runtime's AWS identity to assume a customer-managed role."""

    def __init__(
        self,
        session_factory: Callable[..., Any] | None = None,
        *,
        base_credentials: Mapping[str, str] | None = None,
    ) -> None:
        self._session_factory = session_factory or self._default_session
        self._base_credentials = base_credentials

    async def verify(self, connection: AwsCustomerConnection) -> str:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._verify, connection),
                timeout=_AWS_VERIFICATION_TIMEOUT_SECONDS,
            )
        except TimeoutError as error:
            raise AwsConnectionVerificationError("AWS connection verification timed out") from error
        except AwsConnectionVerificationError:
            raise
        except Exception as error:
            raise AwsConnectionVerificationError(
                "AWS role or state bucket verification failed"
            ) from error

    def _verify(self, connection: AwsCustomerConnection) -> str:
        base_session = self._session_factory(connection.region, self._base_credentials)
        sts = base_session.client("sts", config=_AWS_CALL_CONFIG)
        assumed = cast(
            Mapping[str, object],
            sts.assume_role(
                RoleArn=connection.role_arn,
                RoleSessionName=f"devhub-verify-{connection.id.hex[:16]}",
                ExternalId=connection.external_id,
                DurationSeconds=900,
            ),
        )
        raw_credentials = assumed.get("Credentials")
        if not isinstance(raw_credentials, Mapping):
            raise AwsConnectionVerificationError("AWS role assumption returned no credentials")
        credentials = {
            "aws_access_key_id": raw_credentials.get("AccessKeyId"),
            "aws_secret_access_key": raw_credentials.get("SecretAccessKey"),
            "aws_session_token": raw_credentials.get("SessionToken"),
        }
        if any(not isinstance(value, str) or not value for value in credentials.values()):
            raise AwsConnectionVerificationError("AWS role assumption returned invalid credentials")
        customer_session = self._session_factory(connection.region, credentials)
        customer_sts = customer_session.client("sts", config=_AWS_CALL_CONFIG)
        identity = cast(Mapping[str, object], customer_sts.get_caller_identity())
        account_id = identity.get("Account")
        assumed_arn = identity.get("Arn")
        expected_account = connection.role_arn.split(":")[4]
        expected_role = connection.role_arn.rsplit("/", maxsplit=1)[-1]
        if (
            account_id != expected_account
            or not isinstance(assumed_arn, str)
            or not assumed_arn.startswith(f"arn:aws:sts::{expected_account}:assumed-role/")
            or assumed_arn.split("/")[-2] != expected_role
        ):
            raise AwsConnectionVerificationError("AWS assumed role identity does not match")

        s3 = customer_session.client("s3", config=_AWS_CALL_CONFIG)
        s3.head_bucket(Bucket=connection.state_bucket, ExpectedBucketOwner=expected_account)
        location = cast(
            Mapping[str, object],
            s3.get_bucket_location(Bucket=connection.state_bucket),
        ).get("LocationConstraint")
        bucket_region = "us-east-1" if location is None else str(location)
        if bucket_region == "EU":
            bucket_region = "eu-west-1"
        if bucket_region != connection.region:
            raise AwsConnectionVerificationError("Terraform state bucket is in another region")

        versioning = cast(
            Mapping[str, object], s3.get_bucket_versioning(Bucket=connection.state_bucket)
        )
        if versioning.get("Status") != "Enabled":
            raise AwsConnectionVerificationError("Terraform state bucket versioning is disabled")

        public_access = cast(
            Mapping[str, object],
            s3.get_public_access_block(Bucket=connection.state_bucket),
        ).get("PublicAccessBlockConfiguration")
        if not isinstance(public_access, Mapping) or any(
            public_access.get(field) is not True
            for field in (
                "BlockPublicAcls",
                "IgnorePublicAcls",
                "BlockPublicPolicy",
                "RestrictPublicBuckets",
            )
        ):
            raise AwsConnectionVerificationError(
                "Terraform state bucket public access is not blocked"
            )

        encryption = cast(
            Mapping[str, object], s3.get_bucket_encryption(Bucket=connection.state_bucket)
        ).get("ServerSideEncryptionConfiguration")
        rules = encryption.get("Rules") if isinstance(encryption, Mapping) else None
        algorithms = {
            rule.get("ApplyServerSideEncryptionByDefault", {}).get("SSEAlgorithm")
            for rule in rules or ()
            if isinstance(rule, Mapping)
            and isinstance(rule.get("ApplyServerSideEncryptionByDefault"), Mapping)
        }
        if not algorithms.intersection({"AES256", "aws:kms", "aws:kms:dsse"}):
            raise AwsConnectionVerificationError("Terraform state bucket encryption is not enabled")
        return str(account_id)

    @staticmethod
    def _default_session(region: str, credentials: Mapping[str, object] | None) -> Any:
        import boto3  # type: ignore[import-untyped]

        return boto3.Session(region_name=region, **(dict(credentials) if credentials else {}))
