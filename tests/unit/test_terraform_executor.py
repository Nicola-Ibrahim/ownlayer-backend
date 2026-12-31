import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from hub.domain.infrastructure.aws_connection import (
    AwsCustomerConnection,
)
from hub.domain.infrastructure.terraform_run import (
    TerraformRun,
)
from hub.domain.infrastructure.terraform_stack import (
    AwsVpsStackConfiguration,
    TerraformStack,
)
from worker.jobs.terraform.contracts import (
    TERRAFORM_CLAIM_DURATION_SECONDS,
    TerraformExecutorError,
    TerraformWorkerConfiguration,
    TerraformWorkerConnection,
    TerraformWorkerRun,
    TerraformWorkerStack,
)
from worker.providers.terraform.executor import (
    _COMMAND_TIMEOUT_SECONDS,
    AwsTerraformExecutor,
)


def _executor(tmp_path: Path) -> AwsTerraformExecutor:
    executor = AwsTerraformExecutor(
        terraform_binary="/bin/false",
        blueprint_directory=tmp_path,
        session_factory=lambda *_args, **_kwargs: None,
    )
    return executor


def _worker_inputs(connection, stack, run):
    return (
        TerraformWorkerConnection(
            id=connection.id,
            organization_id=connection.organization_id,
            role_arn=connection.role_arn,
            external_id=connection.external_id,
            region=connection.region,
            state_bucket=connection.state_bucket,
            state_key_prefix=connection.state_key_prefix,
            version=connection.version,
        ),
        TerraformWorkerStack(
            id=stack.id,
            organization_id=stack.organization_id,
            name=stack.name,
            blueprint=stack.blueprint,
            blueprint_version=stack.blueprint_version,
            revision=stack.revision,
            configuration=TerraformWorkerConfiguration(
                ssh_public_key=stack.configuration.ssh_public_key,
                management_cidr=stack.configuration.management_cidr,
                network_cidr=stack.configuration.network_cidr,
                instance_type=stack.configuration.instance_type,
                database_storage_gib=stack.configuration.database_storage_gib,
            ),
        ),
        TerraformWorkerRun(
            id=run.id,
            organization_id=run.organization_id,
            stack_id=run.stack_id,
            stack_revision=run.stack_revision,
            plan_digest=run.plan_digest,
            plan_storage_key=run.plan_storage_key,
        ),
    )


def _plan_file(tmp_path: Path, changes: list[dict[str, object]]) -> Path:
    path = tmp_path / "saved.tfplan"
    path.write_text("opaque")
    plan_json = tmp_path / "plan.json"
    plan_json.write_text(json.dumps({"resource_changes": changes}))
    return path


def _change(resource_type: str, address: str, actions: list[str]) -> dict[str, object]:
    return {
        "type": resource_type,
        "address": address,
        "change": {"actions": actions},
    }


def test_customer_terraform_blueprint_locks_provider_for_readonly_initialization() -> None:
    blueprint = Path("worker/src/worker/templates/terraform/aws-customer-vps/1.0.0")
    lock_file = blueprint / ".terraform.lock.hcl"

    assert lock_file.is_file()
    assert 'provider "registry.terraform.io/hashicorp/aws"' in lock_file.read_text()
    assert 'version     = "5.80.0"' in lock_file.read_text()
    assert 'provider "registry.terraform.io/hashicorp/random"' in lock_file.read_text()
    assert 'version     = "3.6.3"' in lock_file.read_text()
    assert "zh:f4e1e8f23c58c3e8f4371f9c3379a723ab4155246e6b6daad8eb99e16666b2cb" in (
        lock_file.read_text()
    )
    assert "zh:4b4c11ccfba7319e901df2dac836b1ae8f12185e37249e8d870ee10bb87a13fe" in (
        lock_file.read_text()
    )


def test_docker_build_context_includes_the_customer_terraform_blueprint() -> None:
    dockerignore = Path(".dockerignore").read_text().splitlines()
    dockerfile = Path("worker/Dockerfile").read_text()

    assert "!worker/" in dockerignore
    assert "!worker/**" in dockerignore
    assert "**/build" in dockerignore
    assert 'only-include = ["src/worker"]' in Path("worker/pyproject.toml").read_text()
    assert "COPY worker/src worker/src" in dockerfile


def test_plan_summary_returns_only_allowlisted_resource_actions(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    executor._environment = lambda *_args: {}  # type: ignore[method-assign]
    changes = [
        _change("aws_vpc", "aws_vpc.customer", ["create"]),
        _change("random_password", "random_password.database", ["create"]),
        _change("aws_instance", "aws_instance.application", ["no-op"]),
    ]

    def write_plan(*_args: object, output_path: Path, **_kwargs: object) -> None:
        output_path.write_text(json.dumps({"resource_changes": changes}))

    executor._run_to_file = write_plan  # type: ignore[method-assign]
    result = executor._plan_summary(tmp_path, _plan_file(tmp_path, []), None, "us-east-1")

    assert result == ("create aws_vpc.customer", "create random_password.database")
    assert "database_password" not in " ".join(result)


def test_plan_summary_rejects_resource_deletion_and_replacement(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    executor._environment = lambda *_args: {}  # type: ignore[method-assign]

    def write_deletion(*_args: object, output_path: Path, **_kwargs: object) -> None:
        output_path.write_text(
            json.dumps(
                {
                    "resource_changes": [
                        _change("aws_db_instance", "aws_db_instance.customer", ["delete"])
                    ]
                }
            )
        )

    executor._run_to_file = write_deletion  # type: ignore[method-assign]
    with pytest.raises(TerraformExecutorError, match="terraform_destructive_plan_rejected"):
        executor._plan_summary(tmp_path, _plan_file(tmp_path, []), None, "us-east-1")


def test_plan_summary_rejects_unmanaged_resource_types(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    executor._environment = lambda *_args: {}  # type: ignore[method-assign]

    def write_unknown(*_args: object, output_path: Path, **_kwargs: object) -> None:
        output_path.write_text(
            json.dumps(
                {"resource_changes": [_change("aws_iam_user", "aws_iam_user.bad", ["create"])]}
            )
        )

    executor._run_to_file = write_unknown  # type: ignore[method-assign]
    with pytest.raises(TerraformExecutorError, match="terraform_plan_summary_invalid"):
        executor._plan_summary(tmp_path, _plan_file(tmp_path, []), None, "us-east-1")


def test_saved_plan_object_key_is_tenant_and_run_scoped() -> None:
    organization_id = uuid4()
    connection = AwsCustomerConnection.register(
        connection_id=uuid4(),
        organization_id=organization_id,
        role_arn="arn:aws:iam::123456789012:role/DevelopersHub",
        external_id="a-unique-external-id-that-is-long-enough",
        region="us-east-1",
        state_bucket="customer-terraform-state",
        state_key_prefix="developers-hub",
        now=datetime.now(UTC),
    ).verify(account_id="123456789012", now=datetime.now(UTC))
    stack = TerraformStack.create(
        stack_id=uuid4(),
        organization_id=organization_id,
        connection=connection,
        name="project-dev",
        configuration=AwsVpsStackConfiguration(
            ssh_public_key="ssh-ed25519 " + "A" * 48,
            management_cidr="1.1.1.1/32",
        ),
        now=connection.created_at,
    )
    run = TerraformRun.request_plan(run_id=uuid4(), stack=stack, now=connection.created_at)
    executor = _executor(Path("."))

    worker_connection, _worker_stack, worker_run = _worker_inputs(connection, stack, run)
    key = executor._plan_key(worker_connection, worker_run)

    assert key.startswith(f"developers-hub/terraform/{organization_id}/{stack.id}/runs/")
    assert key.endswith(f"{run.id}.tfplan")


def test_plan_artifact_is_uploaded_with_explicit_server_side_encryption(
    tmp_path: Path,
) -> None:
    class S3Client:
        upload: dict[str, object] = {}

        def put_object(self, **kwargs: object) -> None:
            self.upload = kwargs

        def get_bucket_encryption(self, **_kwargs: object) -> dict[str, object]:
            return {
                "ServerSideEncryptionConfiguration": {
                    "Rules": [
                        {
                            "ApplyServerSideEncryptionByDefault": {
                                "SSEAlgorithm": "aws:kms",
                                "KMSMasterKeyID": "arn:aws:kms:us-east-1:123456789012:key/customer",
                            }
                        }
                    ]
                }
            }

    class Session:
        def __init__(self) -> None:
            self.s3 = S3Client()

        def client(self, name: str, **_kwargs: object) -> S3Client:
            assert name == "s3"
            return self.s3

    now = datetime.now(UTC)
    organization_id = uuid4()
    connection = AwsCustomerConnection.register(
        connection_id=uuid4(),
        organization_id=organization_id,
        role_arn="arn:aws:iam::123456789012:role/DevelopersHub",
        external_id="a-unique-external-id-that-is-long-enough",
        region="us-east-1",
        state_bucket="customer-terraform-state",
        state_key_prefix="developers-hub",
        now=now,
    ).verify(account_id="123456789012", now=now)
    stack = TerraformStack.create(
        stack_id=uuid4(),
        organization_id=organization_id,
        connection=connection,
        name="project-dev",
        configuration=AwsVpsStackConfiguration(
            ssh_public_key="ssh-ed25519 " + "A" * 48,
            management_cidr="1.1.1.1/32",
        ),
        now=now,
    )
    run = TerraformRun.request_plan(run_id=uuid4(), stack=stack, now=now)
    session = Session()
    executor = _executor(tmp_path)
    executor._assume_customer_role = lambda _connection: (  # type: ignore[assignment]
        session,
        "123456789012",
        {
            "ServerSideEncryption": "aws:kms",
            "SSEKMSKeyId": "arn:aws:kms:us-east-1:123456789012:key/customer",
        },
    )
    executor._prepare_workspace = lambda *_args, **_kwargs: None  # type: ignore[method-assign]
    executor._environment = lambda *_args: {}  # type: ignore[method-assign]
    executor._plan_summary = lambda *_args: ("create aws_vpc.customer",)  # type: ignore[method-assign]

    def run_terraform(arguments: list[str], **_kwargs: object) -> None:
        plan_path = Path(arguments[-1].removeprefix("-out="))
        plan_path.write_bytes(b"sensitive approved plan")

    executor._run = run_terraform  # type: ignore[method-assign]

    inputs = _worker_inputs(connection, stack, run)
    executor._plan(*inputs)

    assert session.s3.upload["ServerSideEncryption"] == "aws:kms"
    uploaded_key_id = session.s3.upload["SSEKMSKeyId"]
    assert isinstance(uploaded_key_id, str) and uploaded_key_id.endswith(":key/customer")
    assert session.s3.upload["ExpectedBucketOwner"] == "123456789012"


def test_terraform_execution_claim_covers_bounded_commands_and_provider_calls() -> None:
    maximum_commands = timedelta(seconds=2 * _COMMAND_TIMEOUT_SECONDS + 60)
    bounded_aws_calls = timedelta(minutes=15)

    claim_duration = timedelta(seconds=TERRAFORM_CLAIM_DURATION_SECONDS)
    assert claim_duration > maximum_commands + bounded_aws_calls


@pytest.mark.parametrize(
    ("algorithm", "key_id"),
    [
        ("AES256", None),
        ("aws:kms", "arn:aws:kms:us-east-1:123456789012:key/customer"),
        ("aws:kms:dsse", "arn:aws:kms:us-east-1:123456789012:key/customer"),
    ],
)
def test_state_plan_encryption_matches_customer_bucket_default(
    algorithm: str, key_id: str | None
) -> None:
    class S3Client:
        def get_bucket_encryption(self, **kwargs: object) -> dict[str, object]:
            assert kwargs == {
                "Bucket": "customer-state",
                "ExpectedBucketOwner": "123456789012",
            }
            encryption: dict[str, str] = {"SSEAlgorithm": algorithm}
            if key_id is not None:
                encryption["KMSMasterKeyID"] = key_id
            return {
                "ServerSideEncryptionConfiguration": {
                    "Rules": [{"ApplyServerSideEncryptionByDefault": encryption}]
                }
            }

    parameters = AwsTerraformExecutor._state_encryption_parameters(
        S3Client(), bucket="customer-state", account_id="123456789012"
    )

    assert parameters["ServerSideEncryption"] == algorithm
    assert parameters.get("SSEKMSKeyId") == key_id


def test_state_plan_encryption_rejects_missing_bucket_default() -> None:
    class S3Client:
        def get_bucket_encryption(self, **_kwargs: object) -> dict[str, object]:
            return {"ServerSideEncryptionConfiguration": {"Rules": []}}

    with pytest.raises(TerraformExecutorError, match="terraform_state_encryption_unavailable"):
        AwsTerraformExecutor._state_encryption_parameters(
            S3Client(), bucket="customer-state", account_id="123456789012"
        )


def test_executor_rechecks_customer_state_bucket_region_before_each_run(tmp_path: Path) -> None:
    class Client:
        def __init__(self, *, region: str | None = None) -> None:
            self.region = region

        def assume_role(self, **_kwargs: object) -> dict[str, object]:
            return {
                "Credentials": {
                    "AccessKeyId": "temporary-access-key",
                    "SecretAccessKey": "temporary-secret",
                    "SessionToken": "temporary-session",
                }
            }

        def get_caller_identity(self) -> dict[str, str]:
            return {
                "Account": "123456789012",
                "Arn": ("arn:aws:sts::123456789012:assumed-role/DevelopersHub/check-session"),
            }

        def head_bucket(self, **_kwargs: object) -> None:
            return None

        def get_bucket_location(self, **_kwargs: object) -> dict[str, str]:
            return {"LocationConstraint": self.region or "eu-west-1"}

    class Session:
        def __init__(self, *, region: str | None = None) -> None:
            self.region = region

        def client(self, name: str, **_kwargs: object) -> Client:
            if name == "sts":
                return Client(region=self.region)
            if name == "s3":
                return Client(region="eu-west-1")
            raise AssertionError(f"Unexpected AWS client requested: {name}")

    def session_factory(region: str, credentials: dict[str, str] | None) -> Session:
        if credentials is None:
            return Session(region=region)
        return Session(region="us-east-1")

    aws_connection = AwsCustomerConnection.register(
        connection_id=uuid4(),
        organization_id=uuid4(),
        role_arn="arn:aws:iam::123456789012:role/DevelopersHub",
        external_id="a-unique-external-id-that-is-long-enough",
        region="us-east-1",
        state_bucket="customer-terraform-state",
        state_key_prefix="developers-hub",
        now=datetime.now(UTC),
    )
    executor = AwsTerraformExecutor(
        terraform_binary="/bin/false",
        blueprint_directory=tmp_path,
        session_factory=session_factory,
    )

    with pytest.raises(TerraformExecutorError, match="terraform_state_region_mismatch"):
        executor._assume_customer_role(
            TerraformWorkerConnection(
                id=aws_connection.id,
                organization_id=aws_connection.organization_id,
                role_arn=aws_connection.role_arn,
                external_id=aws_connection.external_id,
                region=aws_connection.region,
                state_bucket=aws_connection.state_bucket,
                state_key_prefix=aws_connection.state_key_prefix,
                version=aws_connection.version,
            )
        )
