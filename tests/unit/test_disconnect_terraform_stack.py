import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hub.application.infrastructure.terraform.disconnect_terraform_stack import (
    DisconnectTerraformStackCommand,
    DisconnectTerraformStackHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.infrastructure.aws_connection import (
    AwsCustomerConnection,
)
from hub.domain.infrastructure.terraform_run import (
    TerraformRun,
    TerraformRunStatus,
)
from hub.domain.infrastructure.terraform_stack import (
    AwsVpsStackConfiguration,
    TerraformStack,
    TerraformStackStatus,
)

NOW = datetime(2026, 12, 14, tzinfo=UTC)
ORGANIZATION_ID = uuid4()
ACTOR_ID = uuid4()


def _stack() -> TerraformStack:
    connection = AwsCustomerConnection.register(
        connection_id=uuid4(),
        organization_id=ORGANIZATION_ID,
        role_arn="arn:aws:iam::123456789012:role/DevelopersHub",
        external_id="a-unique-external-id-that-is-long-enough",
        region="eu-central-1",
        state_bucket="customer-terraform-state-123456",
        state_key_prefix="developers-hub/organization",
        now=NOW,
    ).verify(account_id="123456789012", now=NOW + timedelta(seconds=1))
    return TerraformStack.create(
        stack_id=uuid4(),
        organization_id=ORGANIZATION_ID,
        connection=connection,
        name="production",
        configuration=AwsVpsStackConfiguration(
            ssh_public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEtest-public-key test",
            management_cidr="8.8.8.8/32",
        ),
        now=NOW + timedelta(seconds=2),
    )


class Stacks:
    def __init__(self, stack: TerraformStack) -> None:
        self.stack = stack
        self.get_for_update = AsyncMock(return_value=stack)
        self.current_time = AsyncMock(return_value=NOW + timedelta(seconds=3))
        self.save = AsyncMock(return_value=True)


class Runs:
    def __init__(self, run: TerraformRun | None) -> None:
        self.run = run
        self.get_active_for_stack = AsyncMock(return_value=run)
        self.save = AsyncMock()


def _planned_run(stack: TerraformStack) -> TerraformRun:
    pending = TerraformRun.request_plan(run_id=uuid4(), stack=stack, now=NOW)
    return pending.apply_worker_plan_result(
        generation=pending.dispatch_generation,
        stack_revision=pending.stack_revision,
        connection_version=1,
        attempt=1,
        plan_digest="a" * 64,
        plan_storage_key="developers-hub/plan/stack/run.tfplan",
        summary=("create aws_vpc.customer",),
        now=NOW + timedelta(seconds=1),
    )


def test_disconnect_stales_planned_run_and_preserves_customer_infrastructure() -> None:
    stack = _stack()
    planned = _planned_run(stack)
    stacks = Stacks(stack)
    runs = Runs(planned)
    handler = DisconnectTerraformStackHandler(stacks, runs)

    result = asyncio.run(
        handler.execute(
            DisconnectTerraformStackCommand(organization_id=ORGANIZATION_ID, stack_id=stack.id)
        )
    )

    assert result.status is TerraformStackStatus.DISCONNECTED
    staled_run = runs.save.await_args.args[0]
    assert staled_run.status is TerraformRunStatus.STALE
    assert staled_run.plan_digest is None
    stacks.save.assert_awaited_once()


def test_disconnect_rejects_an_in_flight_provider_operation() -> None:
    stack = _stack()
    approved = _planned_run(stack).approve(
        actor_id=ACTOR_ID,
        expected_digest="a" * 64,
        now=NOW + timedelta(seconds=2),
    )
    stack = replace(stack, status=TerraformStackStatus.APPLYING, active_run_id=approved.id)
    stacks = Stacks(stack)
    runs = Runs(approved)
    handler = DisconnectTerraformStackHandler(stacks, runs)

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            handler.execute(
                DisconnectTerraformStackCommand(organization_id=ORGANIZATION_ID, stack_id=stack.id)
            )
        )

    assert error.value.code == "terraform_run_in_progress"
    runs.save.assert_not_awaited()
    stacks.save.assert_not_awaited()
