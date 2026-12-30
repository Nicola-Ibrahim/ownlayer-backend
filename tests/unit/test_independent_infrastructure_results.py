import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hub.application.infrastructure.servers.complete_server_configuration import (
    CompleteServerConfigurationCommand,
    CompleteServerConfigurationHandler,
)
from hub.application.infrastructure.terraform.approve_terraform_plan import (
    ApproveTerraformPlanCommand,
    ApproveTerraformPlanHandler,
)
from hub.application.infrastructure.terraform.complete_terraform_apply import (
    CompleteTerraformApplyCommand,
    CompleteTerraformApplyHandler,
)
from hub.application.infrastructure.terraform.complete_terraform_plan import (
    CompleteTerraformPlanCommand,
    CompleteTerraformPlanHandler,
)
from hub.application.infrastructure.worker_execution_context import (
    GetHostingServerCredentialContextCommand,
    GetHostingServerCredentialContextHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.infrastructure.aws_connection import AwsCustomerConnection
from hub.domain.infrastructure.server import CustomerServerStatus
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationOperation,
    ServerConfigurationStatus,
)
from hub.domain.infrastructure.terraform_run import TerraformRun, TerraformRunStatus
from hub.domain.infrastructure.terraform_stack import (
    AwsVpsStackConfiguration,
    TerraformStack,
    TerraformStackStatus,
)
from ownlayer_contracts.infrastructure import (
    TERRAFORM_APPLY_TOPIC,
    HostingServerCredentialContextRequest,
    ServerConfigurationResultMessage,
    TerraformExecutionResultMessage,
)


def test_terraform_approval_enqueues_apply_with_new_stack_version() -> None:
    now = datetime.now(UTC) - timedelta(seconds=10)
    organization_id = uuid4()
    actor_id = uuid4()
    connection = AwsCustomerConnection.register(
        connection_id=uuid4(),
        organization_id=organization_id,
        role_arn="arn:aws:iam::123456789012:role/Customer",
        external_id="test-external-id-long-enough",
        region="eu-central-1",
        state_bucket="customer-terraform-state-123456",
        state_key_prefix="ownlayer/organization",
        now=now,
    ).verify(account_id="123456789012", now=now + timedelta(seconds=1))
    stack = TerraformStack.create(
        stack_id=uuid4(),
        organization_id=organization_id,
        connection=connection,
        name="production",
        configuration=AwsVpsStackConfiguration(
            ssh_public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEtest-public-key test",
            management_cidr="8.8.8.8/32",
        ),
        now=now + timedelta(seconds=2),
    )
    run = TerraformRun.request_plan(run_id=uuid4(), stack=stack, now=now + timedelta(seconds=3))
    run = run.apply_worker_plan_result(
        generation=0,
        stack_revision=stack.revision,
        connection_version=connection.version,
        attempt=1,
        plan_digest="a" * 64,
        plan_storage_key="plans/production.tfplan",
        summary=("create aws_vpc.customer",),
        now=now + timedelta(seconds=4),
    )
    connections = SimpleNamespace(get_for_update=AsyncMock(return_value=connection))
    stacks = SimpleNamespace(
        get_for_update=AsyncMock(return_value=stack), save=AsyncMock(return_value=True)
    )
    runs = SimpleNamespace(get_for_update=AsyncMock(return_value=run), save=AsyncMock())
    outbox = SimpleNamespace(schedule=AsyncMock())
    handler = ApproveTerraformPlanHandler(
        connections, stacks, runs, outbox, SimpleNamespace(user_id=actor_id)
    )

    result = asyncio.run(
        handler.execute(
            ApproveTerraformPlanCommand(
                organization_id=organization_id,
                stack_id=stack.id,
                run_id=run.id,
                plan_digest="a" * 64,
                acknowledge_customer_cloud_costs=True,
            )
        )
    )

    assert result.status is TerraformRunStatus.APPROVED
    scheduled = outbox.schedule.await_args.args[0]
    assert scheduled.topic == TERRAFORM_APPLY_TOPIC
    assert scheduled.payload["expected_stack_version"] == stack.version + 1


def test_hosting_credential_context_requires_selected_server_and_successful_configuration() -> None:
    project_id, server_id, organization_id = uuid4(), uuid4(), uuid4()
    server = SimpleNamespace(
        id=server_id,
        organization_id=organization_id,
        status=CustomerServerStatus.VERIFIED,
        version=7,
        hostname="vps.example.test",
        port=2222,
        username="devops",
        host_key_fingerprint="SHA256:" + "A" * 43,
    )
    onboarding = SimpleNamespace(
        revision=12,
        organization_id=organization_id,
        stage=ProjectOnboardingStage.DELIVERY_CONFIGURING,
        parameters=SimpleNamespace(
            development_server_id=server_id,
            production_server_id=uuid4(),
        ),
    )
    onboardings = SimpleNamespace(get_for_update=AsyncMock(return_value=onboarding))
    configurations = SimpleNamespace(
        get_latest=AsyncMock(
            return_value=SimpleNamespace(
                status=ServerConfigurationStatus.SUCCEEDED,
                expected_server_version=7,
            )
        )
    )
    servers = SimpleNamespace(
        get_for_update=AsyncMock(return_value=(server, b"ciphertext", "key-v1"))
    )

    class Cipher:
        def decrypt(self, **_values):
            return SimpleNamespace(value="-----BEGIN OPENSSH PRIVATE KEY-----\nworker-test\n")

    request = HostingServerCredentialContextRequest(
        project_id=project_id,
        onboarding_revision=12,
        server_id=server_id,
        expected_server_version=7,
    )
    result = asyncio.run(
        GetHostingServerCredentialContextHandler(
            onboardings, servers, configurations, Cipher()
        ).execute(GetHostingServerCredentialContextCommand(request=request))
    )

    assert result.project_id == project_id
    assert result.onboarding_revision == 12
    assert result.server_id == server_id
    assert result.private_key.get_secret_value().startswith("-----BEGIN OPENSSH PRIVATE KEY-----")


def test_configuration_result_rejects_changed_server_version() -> None:
    operation_id = uuid4()
    created_at = datetime.now(UTC)
    operation = SimpleNamespace(
        id=operation_id,
        organization_id=uuid4(),
        server_id=uuid4(),
        dispatch_generation=3,
        expected_server_version=8,
        status=ServerConfigurationStatus.PENDING,
        attempts=0,
        created_at=created_at,
        deadline_at=created_at + timedelta(hours=1),
    )
    configuration_repository = SimpleNamespace(get_for_update=AsyncMock(return_value=operation))
    server_repository = SimpleNamespace(
        get_for_update=AsyncMock(
            return_value=(
                SimpleNamespace(version=9, status=CustomerServerStatus.VERIFIED),
                b"ciphertext",
                "key",
            )
        )
    )
    message = ServerConfigurationResultMessage(
        operation_id=operation_id,
        generation=3,
        expected_server_version=8,
        attempt=1,
        outcome="succeeded",
        occurred_at=created_at + timedelta(seconds=1),
    )

    result = asyncio.run(
        CompleteServerConfigurationHandler(server_repository, configuration_repository).execute(
            CompleteServerConfigurationCommand(message=message)
        )
    )

    assert result.applied is False
    assert server_repository.get_for_update.await_count == 1


def test_cancelled_server_configuration_ignores_late_worker_result() -> None:
    now = datetime.now(UTC)
    operation = ServerConfigurationOperation.request(
        operation_id=uuid4(),
        organization_id=uuid4(),
        server_id=uuid4(),
        expected_server_version=8,
        now=now,
    ).cancel(now=now + timedelta(seconds=1))
    configurations = SimpleNamespace(get_for_update=AsyncMock(return_value=operation))
    servers = SimpleNamespace(get_for_update=AsyncMock())
    message = ServerConfigurationResultMessage(
        operation_id=operation.id,
        generation=operation.dispatch_generation,
        expected_server_version=operation.expected_server_version,
        attempt=1,
        outcome="failed",
        error_code="configuration_context_rejected",
        occurred_at=now + timedelta(seconds=2),
    )

    result = asyncio.run(
        CompleteServerConfigurationHandler(servers, configurations).execute(
            CompleteServerConfigurationCommand(message=message)
        )
    )

    assert result.applied is False
    assert result.duplicate is False
    servers.get_for_update.assert_not_awaited()


def test_server_configuration_result_rejects_timestamp_before_operation() -> None:
    created_at = datetime.now(UTC)
    operation = SimpleNamespace(
        id=uuid4(),
        organization_id=uuid4(),
        server_id=uuid4(),
        dispatch_generation=2,
        expected_server_version=8,
        status=ServerConfigurationStatus.PENDING,
        attempts=0,
        created_at=created_at,
        deadline_at=created_at + timedelta(hours=1),
    )
    configurations = SimpleNamespace(get_for_update=AsyncMock(return_value=operation))
    servers = SimpleNamespace(get_for_update=AsyncMock())
    message = ServerConfigurationResultMessage(
        operation_id=operation.id,
        generation=2,
        expected_server_version=8,
        attempt=1,
        outcome="failed",
        error_code="configuration_failed",
        occurred_at=created_at - timedelta(seconds=1),
    )

    with pytest.raises(HubApplicationError, match="timestamp is invalid"):
        asyncio.run(
            CompleteServerConfigurationHandler(servers, configurations).execute(
                CompleteServerConfigurationCommand(message=message)
            )
        )


def test_terraform_plan_result_rejects_changed_stack_version() -> None:
    created_at = datetime.now(UTC)
    run_id = uuid4()
    organization_id = uuid4()
    stack_id = uuid4()
    run = SimpleNamespace(
        id=run_id,
        organization_id=organization_id,
        stack_id=stack_id,
        dispatch_generation=4,
        stack_revision=2,
        status=TerraformRunStatus.PENDING,
        created_at=created_at,
        deadline_at=created_at + timedelta(hours=1),
    )
    runs = SimpleNamespace(get_for_update=AsyncMock(return_value=run))
    stacks = SimpleNamespace(
        get_for_update=AsyncMock(return_value=SimpleNamespace(revision=2, version=10))
    )
    connections = SimpleNamespace(get_for_update=AsyncMock())
    message = TerraformExecutionResultMessage(
        run_id=run_id,
        generation=4,
        stage="plan",
        stack_revision=2,
        stack_version=9,
        connection_version=5,
        attempt=1,
        outcome="failed",
        error_code="provider_unavailable",
        occurred_at=created_at + timedelta(seconds=1),
    )

    result = asyncio.run(
        CompleteTerraformPlanHandler(connections, stacks, runs).execute(
            CompleteTerraformPlanCommand(message=message)
        )
    )

    assert result.applied is False
    connections.get_for_update.assert_not_awaited()


def test_terraform_apply_result_rejects_changed_stack_version() -> None:
    created_at = datetime.now(UTC)
    run_id = uuid4()
    organization_id = uuid4()
    stack_id = uuid4()
    run = SimpleNamespace(
        id=run_id,
        organization_id=organization_id,
        stack_id=stack_id,
        dispatch_generation=4,
        stack_revision=2,
        status=TerraformRunStatus.APPROVED,
        created_at=created_at,
        deadline_at=created_at + timedelta(hours=1),
    )
    runs = SimpleNamespace(get_for_update=AsyncMock(return_value=run))
    stacks = SimpleNamespace(
        get_for_update=AsyncMock(
            return_value=SimpleNamespace(
                revision=2,
                version=10,
                active_run_id=run_id,
                status=TerraformStackStatus.APPLYING,
            )
        )
    )
    connections = SimpleNamespace(get_for_update=AsyncMock())
    message = TerraformExecutionResultMessage(
        run_id=run_id,
        generation=4,
        stage="apply",
        stack_revision=2,
        stack_version=9,
        connection_version=5,
        attempt=1,
        outcome="failed",
        error_code="provider_unavailable",
        occurred_at=created_at + timedelta(seconds=1),
    )

    result = asyncio.run(
        CompleteTerraformApplyHandler(connections, stacks, runs).execute(
            CompleteTerraformApplyCommand(message=message)
        )
    )

    assert result.applied is False
    connections.get_for_update.assert_not_awaited()
