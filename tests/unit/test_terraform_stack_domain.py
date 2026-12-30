from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hub.domain.errors import DomainError
from hub.domain.infrastructure.aws_connection import (
    AwsConnectionStatus,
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
ORG_ID = uuid4()
ACTOR_ID = uuid4()
CONNECTION = AwsCustomerConnection.register(
    connection_id=uuid4(),
    organization_id=ORG_ID,
    role_arn="arn:aws:iam::123456789012:role/DevelopersHubCustomerInfrastructure",
    external_id="b6a1a2e3-7b35-4d40-bbb7-c89fd7850ed5",
    region="eu-central-1",
    state_bucket="customer-terraform-state-123456",
    state_key_prefix="developers-hub/organization",
    now=NOW,
).verify(account_id="123456789012", now=NOW + timedelta(seconds=1))
CONFIGURATION = AwsVpsStackConfiguration(
    ssh_public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEtest-public-key test",
    management_cidr="8.8.8.8/32",
)


def stack() -> TerraformStack:
    return TerraformStack.create(
        stack_id=uuid4(),
        organization_id=ORG_ID,
        connection=CONNECTION,
        name="production",
        configuration=CONFIGURATION,
        now=NOW + timedelta(seconds=2),
    )


def test_aws_connection_requires_restricted_role_and_customer_state() -> None:
    with pytest.raises(DomainError):
        AwsCustomerConnection.register(
            connection_id=uuid4(),
            organization_id=ORG_ID,
            role_arn="arn:aws:iam::123456789012:user/customer",
            external_id="b6a1a2e3-7b35-4d40-bbb7-c89fd7850ed5",
            region="eu-central-1",
            state_bucket="customer-terraform-state-123456",
            state_key_prefix="developers-hub/organization",
            now=NOW,
        )


def test_unverified_or_cross_organization_connection_cannot_create_stack() -> None:
    unverified = AwsCustomerConnection.register(
        connection_id=uuid4(),
        organization_id=ORG_ID,
        role_arn="arn:aws:iam::123456789012:role/DevelopersHubCustomerInfrastructure",
        external_id="b6a1a2e3-7b35-4d40-bbb7-c89fd7850ed5",
        region="eu-central-1",
        state_bucket="customer-terraform-state-123456",
        state_key_prefix="developers-hub/organization",
        now=NOW,
    )
    with pytest.raises(DomainError):
        TerraformStack.create(
            stack_id=uuid4(),
            organization_id=ORG_ID,
            connection=unverified,
            name="production",
            configuration=CONFIGURATION,
            now=NOW,
        )
    with pytest.raises(DomainError):
        TerraformStack.create(
            stack_id=uuid4(),
            organization_id=uuid4(),
            connection=CONNECTION,
            name="production",
            configuration=CONFIGURATION,
            now=NOW,
        )


def test_stack_requires_restricted_management_ingress_and_allowlisted_instance() -> None:
    with pytest.raises(DomainError):
        AwsVpsStackConfiguration(
            ssh_public_key=CONFIGURATION.ssh_public_key,
            management_cidr="0.0.0.0/0",
        )
    with pytest.raises(DomainError):
        AwsVpsStackConfiguration(
            ssh_public_key=CONFIGURATION.ssh_public_key,
            management_cidr="8.8.8.8/32",
            instance_type="m7i.48xlarge",
        )


def planned_run(run: TerraformRun) -> TerraformRun:
    return run.apply_worker_plan_result(
        generation=run.dispatch_generation,
        stack_revision=run.stack_revision,
        connection_version=CONNECTION.version,
        attempt=1,
        plan_digest="a" * 64,
        plan_storage_key="developers-hub/plan/stack/run.tfplan",
        summary=("+ aws_vpc.customer", "+ aws_instance.customer"),
        now=NOW + timedelta(seconds=2),
    )


def test_plan_must_be_approved_by_digest_before_apply_result() -> None:
    terraform_stack = stack()
    run = TerraformRun.request_plan(run_id=uuid4(), stack=terraform_stack, now=NOW)
    planned = planned_run(run)
    with pytest.raises(DomainError):
        planned.approve(
            actor_id=ACTOR_ID,
            expected_digest="0" * 64,
            now=NOW + timedelta(seconds=3),
        )
    approved = planned.approve(
        actor_id=ACTOR_ID,
        expected_digest=planned.plan_digest or "",
        now=NOW + timedelta(seconds=3),
    )
    completed = approved.apply_worker_apply_result(
        generation=approved.dispatch_generation,
        stack_revision=approved.stack_revision,
        connection_version=CONNECTION.version,
        attempt=1,
        expected_digest=approved.plan_digest or "",
        outputs={"instance_id": "i-0123456789abcdef0"},
        now=NOW + timedelta(minutes=1),
    )
    assert completed.status is TerraformRunStatus.SUCCEEDED
    assert completed.approved_by == ACTOR_ID


def test_stale_plan_cannot_be_applied_and_active_stack_run_is_fenced() -> None:
    terraform_stack = stack()
    run = TerraformRun.request_plan(run_id=uuid4(), stack=terraform_stack, now=NOW)
    planned = planned_run(run)
    approved = planned.approve(
        actor_id=ACTOR_ID,
        expected_digest=planned.plan_digest or "",
        now=NOW + timedelta(seconds=2),
    )
    applying = terraform_stack.begin_apply(
        run_id=approved.id,
        connection=CONNECTION,
        now=NOW + timedelta(seconds=3),
    )
    with pytest.raises(DomainError):
        applying.begin_apply(run_id=uuid4(), connection=CONNECTION, now=NOW + timedelta(seconds=4))
    finished = applying.finish_apply(
        run_id=approved.id,
        succeeded=False,
        now=NOW + timedelta(seconds=5),
    )
    assert finished.status is TerraformStackStatus.FAILED
    stale = approved.stale(now=NOW + timedelta(hours=3))
    assert stale.status is TerraformRunStatus.STALE
    assert stale.plan_digest is None
    assert CONNECTION.status is AwsConnectionStatus.VERIFIED


def test_dispatch_recovery_advances_idempotency_generation_only_for_queued_stages() -> None:
    pending = TerraformRun.request_plan(run_id=uuid4(), stack=stack(), now=NOW)
    rearmed = pending.rearm_dispatch(now=NOW + timedelta(seconds=1))
    assert rearmed.status is TerraformRunStatus.PENDING
    assert rearmed.dispatch_generation == pending.dispatch_generation + 1

    with pytest.raises(DomainError):
        pending.rearm_dispatch(now=NOW + timedelta(hours=3))


def test_succeeded_run_requires_nonempty_allowlisted_outputs() -> None:
    run = TerraformRun.request_plan(run_id=uuid4(), stack=stack(), now=NOW)
    planned = planned_run(run)
    approved = planned.approve(
        actor_id=ACTOR_ID,
        expected_digest=planned.plan_digest or "",
        now=NOW + timedelta(seconds=2),
    )
    with pytest.raises(DomainError):
        approved.apply_worker_apply_result(
            generation=approved.dispatch_generation,
            stack_revision=approved.stack_revision,
            connection_version=CONNECTION.version,
            attempt=1,
            expected_digest=approved.plan_digest or "",
            outputs={},
            now=NOW + timedelta(seconds=4),
        )
