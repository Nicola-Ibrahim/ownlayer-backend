"""Bounded Terraform CLI execution for the fixed customer AWS blueprint."""

import asyncio
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, cast

from botocore.config import Config  # type: ignore[import-untyped]

from worker.jobs.terraform.contracts import (
    TerraformExecutor,
    TerraformExecutorError,
    TerraformPlanArtifact,
    TerraformWorkerConnection,
    TerraformWorkerRun,
    TerraformWorkerStack,
)

_AWS_CONFIG = Config(
    connect_timeout=5,
    read_timeout=30,
    retries={"mode": "standard", "total_max_attempts": 3},
)
_COMMAND_TIMEOUT_SECONDS = 40 * 60
_MAX_PLAN_BYTES = 100 * 1024 * 1024
_MAX_OUTPUT_BYTES = 2 * 1024 * 1024
_RESOURCE_TYPES = frozenset(
    {
        "aws_vpc",
        "aws_internet_gateway",
        "aws_subnet",
        "aws_route_table",
        "aws_route",
        "aws_route_table_association",
        "aws_security_group",
        "aws_key_pair",
        "aws_instance",
        "aws_db_subnet_group",
        "aws_db_instance",
        "aws_secretsmanager_secret",
        "aws_secretsmanager_secret_version",
        "random_password",
    }
)
_OUTPUT_NAMES = frozenset(
    {"vpc_id", "instance_id", "public_ip", "database_endpoint", "database_secret_arn"}
)


class AwsTerraformExecutor(TerraformExecutor):
    """Run only the repository-owned template and keep credentials and plans ephemeral."""

    def __init__(
        self,
        *,
        terraform_binary: str,
        blueprint_directory: Path,
        session_factory: Any | None = None,
    ) -> None:
        self._terraform_binary = terraform_binary
        self._blueprint_directory = blueprint_directory
        self._session_factory = session_factory or self._default_session

    async def plan(
        self,
        connection: TerraformWorkerConnection,
        stack: TerraformWorkerStack,
        run: TerraformWorkerRun,
    ) -> TerraformPlanArtifact:
        return await asyncio.to_thread(self._plan, connection, stack, run)

    async def apply(
        self,
        connection: TerraformWorkerConnection,
        stack: TerraformWorkerStack,
        run: TerraformWorkerRun,
    ) -> dict[str, str]:
        return await asyncio.to_thread(self._apply, connection, stack, run)

    def _plan(
        self,
        connection: TerraformWorkerConnection,
        stack: TerraformWorkerStack,
        run: TerraformWorkerRun,
    ) -> TerraformPlanArtifact:
        customer_session, account_id, encryption = self._assume_customer_role(connection)
        s3 = customer_session.client("s3", config=_AWS_CONFIG)
        key = self._plan_key(connection, run)
        with tempfile.TemporaryDirectory(prefix="devhub-terraform-") as temporary:
            workspace = Path(temporary)
            os.chmod(workspace, 0o700)
            self._prepare_workspace(
                workspace,
                connection,
                stack,
                account_id,
                customer_session,
                include_variables=True,
            )
            plan_path = workspace / "approved.tfplan"
            self._run(
                [
                    "plan",
                    "-input=false",
                    "-no-color",
                    "-lock-timeout=5m",
                    f"-out={plan_path}",
                ],
                cwd=workspace,
                environment=self._environment(customer_session, connection.region, workspace),
                timeout=_COMMAND_TIMEOUT_SECONDS,
                error_code="terraform_plan_failed",
            )
            size = plan_path.stat().st_size
            if size == 0 or size > _MAX_PLAN_BYTES:
                raise TerraformExecutorError("terraform_plan_size_invalid")
            summary = self._plan_summary(workspace, plan_path, customer_session, connection.region)
            plan_bytes = plan_path.read_bytes()
            digest = hashlib.sha256(plan_bytes).hexdigest()
            s3.put_object(
                Bucket=connection.state_bucket,
                Key=key,
                Body=plan_bytes,
                ExpectedBucketOwner=account_id,
                ContentType="application/octet-stream",
                Metadata={"sha256": digest, "run-id": str(run.id)},
                **encryption,
            )
            return TerraformPlanArtifact(storage_key=key, digest=digest, summary=summary)

    def _apply(
        self,
        connection: TerraformWorkerConnection,
        stack: TerraformWorkerStack,
        run: TerraformWorkerRun,
    ) -> dict[str, str]:
        if run.plan_digest is None or run.plan_storage_key is None:
            raise TerraformExecutorError("terraform_plan_unavailable")
        if run.plan_storage_key != self._plan_key(connection, run):
            raise TerraformExecutorError("terraform_plan_reference_invalid")
        customer_session, account_id, _encryption = self._assume_customer_role(connection)
        s3 = customer_session.client("s3", config=_AWS_CONFIG)
        response = s3.get_object(
            Bucket=connection.state_bucket,
            Key=run.plan_storage_key,
            ExpectedBucketOwner=account_id,
        )
        body = response["Body"]
        try:
            content_length = int(response.get("ContentLength", 0))
            if content_length <= 0 or content_length > _MAX_PLAN_BYTES:
                raise TerraformExecutorError("terraform_plan_size_invalid")
            with tempfile.TemporaryDirectory(prefix="devhub-terraform-") as temporary:
                workspace = Path(temporary)
                os.chmod(workspace, 0o700)
                self._prepare_workspace(
                    workspace,
                    connection,
                    stack,
                    account_id,
                    customer_session,
                    include_variables=False,
                )
                plan_path = workspace / "approved.tfplan"
                data = body.read(_MAX_PLAN_BYTES + 1)
                if len(data) != content_length or len(data) > _MAX_PLAN_BYTES:
                    raise TerraformExecutorError("terraform_plan_size_invalid")
                if hashlib.sha256(data).hexdigest() != run.plan_digest:
                    raise TerraformExecutorError("terraform_plan_digest_mismatch")
                plan_path.write_bytes(data)
                os.chmod(plan_path, 0o600)
                environment = self._environment(customer_session, connection.region, workspace)
                self._run(
                    ["apply", "-input=false", "-no-color", str(plan_path)],
                    cwd=workspace,
                    environment=environment,
                    timeout=_COMMAND_TIMEOUT_SECONDS,
                    error_code="terraform_apply_failed",
                )
                return self._outputs(workspace, environment)
        finally:
            body.close()

    def _prepare_workspace(
        self,
        workspace: Path,
        connection: TerraformWorkerConnection,
        stack: TerraformWorkerStack,
        expected_bucket_owner: str,
        customer_session: Any,
        *,
        include_variables: bool,
    ) -> None:
        if not self._blueprint_directory.is_dir():
            raise TerraformExecutorError("terraform_blueprint_unavailable")
        shutil.copytree(self._blueprint_directory, workspace, dirs_exist_ok=True)
        state_key = (
            f"{connection.state_key_prefix}/terraform/{stack.organization_id}/"
            f"{stack.id}/terraform.tfstate"
        )
        backend_config = {
            "bucket": connection.state_bucket,
            "key": state_key,
            "region": connection.region,
            "encrypt": "true",
            "use_lockfile": "true",
            "expected_bucket_owner": expected_bucket_owner,
        }
        self._run(
            [
                "init",
                "-input=false",
                "-no-color",
                "-lockfile=readonly",
                *[f"-backend-config={key}={value}" for key, value in backend_config.items()],
            ],
            cwd=workspace,
            environment=self._environment(customer_session, connection.region, workspace),
            timeout=_COMMAND_TIMEOUT_SECONDS,
            error_code="terraform_init_failed",
        )
        if include_variables:
            config = stack.configuration
            tfvars = {
                "aws_region": connection.region,
                "stack_id": str(stack.id),
                "stack_name": stack.name,
                "vpc_cidr": config.network_cidr,
                "management_cidr": config.management_cidr,
                "instance_type": config.instance_type,
                "database_storage_gib": config.database_storage_gib,
                "ssh_public_key": config.ssh_public_key,
            }
            variables_path = workspace / "terraform.tfvars.json"
            variables_path.write_text(json.dumps(tfvars, separators=(",", ":")))
            os.chmod(variables_path, 0o600)

    def _plan_summary(
        self,
        workspace: Path,
        plan_path: Path,
        customer_session: Any,
        region: str,
    ) -> tuple[str, ...]:
        output_path = workspace / "plan.json"
        self._run_to_file(
            ["show", "-json", str(plan_path)],
            cwd=workspace,
            environment=self._environment(customer_session, region, workspace),
            timeout=60,
            output_path=output_path,
            max_output_bytes=50 * 1024 * 1024,
            error_code="terraform_plan_inspection_failed",
        )
        if output_path.stat().st_size > 50 * 1024 * 1024:
            raise TerraformExecutorError("terraform_plan_summary_too_large")
        try:
            plan_data = json.loads(output_path.read_text())
            changes = plan_data["resource_changes"]
            if not isinstance(changes, list):
                raise ValueError
            summary: list[str] = []
            for item in changes:
                if not isinstance(item, dict):
                    raise ValueError
                resource_type = item.get("type")
                address = item.get("address")
                actions = item.get("change", {}).get("actions")
                if (
                    resource_type not in _RESOURCE_TYPES
                    or not isinstance(address, str)
                    or not re.fullmatch(r'[A-Za-z0-9_.\[\]"-]{1,300}', address)
                    or not isinstance(actions, list)
                    or any(
                        action not in {"no-op", "read", "create", "update", "delete"}
                        for action in actions
                    )
                ):
                    raise ValueError
                if "delete" in actions:
                    raise TerraformExecutorError("terraform_destructive_plan_rejected")
                if actions not in (["no-op"], ["read"]):
                    summary.append(f"{'+'.join(actions)} {address}")
            if len(summary) > 500:
                raise TerraformExecutorError("terraform_plan_summary_too_large")
            return tuple(summary)
        except TerraformExecutorError:
            raise
        except Exception as error:
            raise TerraformExecutorError("terraform_plan_summary_invalid") from error

    def _outputs(self, workspace: Path, environment: dict[str, str]) -> dict[str, str]:
        output_path = workspace / "outputs.json"
        self._run_to_file(
            ["output", "-json"],
            cwd=workspace,
            environment=environment,
            timeout=60,
            output_path=output_path,
            max_output_bytes=_MAX_OUTPUT_BYTES,
            error_code="terraform_outputs_unavailable",
        )
        try:
            raw: dict[str, Any] = json.loads(output_path.read_text())
            result = {
                name: value["value"]
                for name, value in raw.items()
                if name in _OUTPUT_NAMES
                and isinstance(value, dict)
                and isinstance(value.get("value"), str)
            }
            if not result:
                raise ValueError
            return cast(dict[str, str], result)
        except Exception as error:
            raise TerraformExecutorError("terraform_outputs_invalid") from error

    def _run(
        self,
        arguments: list[str],
        *,
        cwd: Path,
        environment: dict[str, str],
        timeout: int,
        error_code: str,
    ) -> None:
        process = subprocess.Popen(
            [self._terraform_binary, *arguments],
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._wait(process, timeout=timeout)
        if process.returncode != 0:
            raise TerraformExecutorError(error_code)

    def _run_to_file(
        self,
        arguments: list[str],
        *,
        cwd: Path,
        environment: dict[str, str],
        timeout: int,
        output_path: Path,
        max_output_bytes: int,
        error_code: str,
    ) -> None:
        with output_path.open("wb") as stdout:
            process = subprocess.Popen(
                [self._terraform_binary, *arguments],
                cwd=cwd,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._wait(
                process,
                timeout=timeout,
                output_path=output_path,
                max_output_bytes=max_output_bytes,
            )
            if process.returncode != 0:
                raise TerraformExecutorError(error_code)

    @staticmethod
    def _wait(
        process: subprocess.Popen[bytes],
        *,
        timeout: int,
        output_path: Path | None = None,
        max_output_bytes: int | None = None,
    ) -> None:
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            if output_path is not None and max_output_bytes is not None:
                if output_path.stat().st_size > max_output_bytes:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    raise TerraformExecutorError("terraform_output_limit_exceeded")
            if time.monotonic() >= deadline:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                raise TerraformExecutorError("terraform_timeout")
            time.sleep(0.1)
        if output_path is not None and max_output_bytes is not None:
            if output_path.stat().st_size > max_output_bytes:
                raise TerraformExecutorError("terraform_output_limit_exceeded")

    def _environment(self, customer_session: Any, region: str, workspace: Path) -> dict[str, str]:
        credentials = customer_session.get_credentials()
        if credentials is None:
            raise TerraformExecutorError("aws_credentials_unavailable")
        frozen = credentials.get_frozen_credentials()
        return {
            **self._environment_for_region(region, workspace),
            "AWS_ACCESS_KEY_ID": frozen.access_key,
            "AWS_SECRET_ACCESS_KEY": frozen.secret_key,
            "AWS_SESSION_TOKEN": frozen.token or "",
        }

    @staticmethod
    def _environment_for_region(region: str, workspace: Path) -> dict[str, str]:
        return {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(workspace),
            "TMPDIR": str(workspace),
            "AWS_DEFAULT_REGION": region,
            "AWS_REGION": region,
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
            "AWS_CONFIG_FILE": "/dev/null",
            "TF_IN_AUTOMATION": "1",
            "TF_INPUT": "0",
        }

    def _assume_customer_role(
        self, connection: TerraformWorkerConnection
    ) -> tuple[Any, str, dict[str, str]]:
        try:
            base_session = self._session_factory(connection.region, None)
            sts = base_session.client("sts", config=_AWS_CONFIG)
            assumed = sts.assume_role(
                RoleArn=connection.role_arn,
                RoleSessionName=f"devhub-tf-{connection.id.hex[:16]}",
                ExternalId=connection.external_id,
                DurationSeconds=3600,
            )
            credentials = assumed["Credentials"]
            account_id = connection.role_arn.split(":")[4]
            session = self._session_factory(
                connection.region,
                {
                    "aws_access_key_id": credentials["AccessKeyId"],
                    "aws_secret_access_key": credentials["SecretAccessKey"],
                    "aws_session_token": credentials["SessionToken"],
                },
            )
            identity = session.client("sts", config=_AWS_CONFIG).get_caller_identity()
            assumed_arn = identity.get("Arn")
            expected_role = connection.role_arn.rsplit("/", maxsplit=1)[-1]
            if (
                identity.get("Account") != account_id
                or not isinstance(assumed_arn, str)
                or not assumed_arn.startswith(f"arn:aws:sts::{account_id}:assumed-role/")
                or assumed_arn.split("/")[-2] != expected_role
            ):
                raise TerraformExecutorError("aws_account_mismatch")
            s3 = session.client("s3", config=_AWS_CONFIG)
            s3.head_bucket(Bucket=connection.state_bucket, ExpectedBucketOwner=account_id)
            location = s3.get_bucket_location(Bucket=connection.state_bucket).get(
                "LocationConstraint"
            )
            bucket_region = "us-east-1" if location is None else str(location)
            if bucket_region == "EU":
                bucket_region = "eu-west-1"
            if bucket_region != connection.region:
                raise TerraformExecutorError("terraform_state_region_mismatch")
            encryption = self._state_encryption_parameters(
                s3, bucket=connection.state_bucket, account_id=account_id
            )
            versioning = s3.get_bucket_versioning(Bucket=connection.state_bucket)
            if versioning.get("Status") != "Enabled":
                raise TerraformExecutorError("terraform_state_versioning_unavailable")
            public_access = s3.get_public_access_block(Bucket=connection.state_bucket).get(
                "PublicAccessBlockConfiguration", {}
            )
            if any(
                public_access.get(field) is not True
                for field in (
                    "BlockPublicAcls",
                    "IgnorePublicAcls",
                    "BlockPublicPolicy",
                    "RestrictPublicBuckets",
                )
            ):
                raise TerraformExecutorError("terraform_state_public_access_unrestricted")
            return session, account_id, encryption
        except TerraformExecutorError:
            raise
        except Exception as error:
            raise TerraformExecutorError("aws_connection_unavailable") from error

    @staticmethod
    def _state_encryption_parameters(s3: Any, *, bucket: str, account_id: str) -> dict[str, str]:
        try:
            response = s3.get_bucket_encryption(Bucket=bucket, ExpectedBucketOwner=account_id).get(
                "ServerSideEncryptionConfiguration", {}
            )
            rules = response.get("Rules", [])
            defaults = [rule for rule in rules if isinstance(rule, dict) and not rule.get("Filter")]
            if len(defaults) != 1:
                raise ValueError
            encryption = defaults[0].get("ApplyServerSideEncryptionByDefault", {})
            algorithm = encryption.get("SSEAlgorithm")
            if algorithm not in {"AES256", "aws:kms", "aws:kms:dsse"}:
                raise ValueError
            parameters = {"ServerSideEncryption": algorithm}
            key_id = encryption.get("KMSMasterKeyID")
            if key_id is not None:
                if algorithm not in {"aws:kms", "aws:kms:dsse"} or not isinstance(key_id, str):
                    raise ValueError
                parameters["SSEKMSKeyId"] = key_id
            return parameters
        except Exception as error:
            raise TerraformExecutorError("terraform_state_encryption_unavailable") from error

    @staticmethod
    def _plan_key(connection: TerraformWorkerConnection, run: TerraformWorkerRun) -> str:
        return (
            f"{connection.state_key_prefix}/terraform/{run.organization_id}/"
            f"{run.stack_id}/runs/{run.id}.tfplan"
        )

    @staticmethod
    def _default_session(region: str, credentials: dict[str, str] | None = None) -> Any:
        import boto3  # type: ignore[import-untyped]

        return boto3.Session(region_name=region, **(credentials or {}))
