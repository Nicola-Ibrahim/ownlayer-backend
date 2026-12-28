"""PostgreSQL durability and transaction boundaries for Terraform runs."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from conftest import add_test_organization
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import Session
from test_foundation_postgres import async_engine_for

from hub.application.infrastructure.terraform.disconnect_terraform_stack import (
    DisconnectTerraformStackCommand,
)
from hub.domain.infrastructure.aws_connection import (
    AwsCustomerConnection,
)
from hub.domain.infrastructure.terraform_run import (
    TerraformRun,
    TerraformRunStage,
    TerraformRunStatus,
)
from hub.domain.infrastructure.terraform_stack import (
    AwsVpsStackConfiguration,
    TerraformStack,
    TerraformStackStatus,
)
from hub.infra.persistence.authorization import SQLAlchemyAuthorizationRepository
from hub.infra.persistence.infrastructure.aws import (
    SQLAlchemyAwsCustomerConnectionRepository,
)
from hub.infra.persistence.infrastructure.terraform import (
    SQLAlchemyTerraformRunRepository,
    SQLAlchemyTerraformStackRepository,
)
from identity.infra.authority import SQLAlchemyIdentityUserDirectory
from identity.infra.persistence.models.user import UserRow
from worker.jobs.terraform.contracts import TerraformPlanArtifact
from worker.jobs.terraform.execute import ExecuteTerraformJob
from worker.persistence.infrastructure import SQLAlchemyTerraformExecution

pytestmark = pytest.mark.postgres


def test_terraform_plan_and_approved_apply_are_persisted_around_external_execution(
    postgres_engine,
) -> None:
    user_id = uuid4()
    organization_id = uuid4()
    connection_id = uuid4()
    stack_id = uuid4()
    plan_run_id = uuid4()
    now = datetime.now(UTC)
    with Session(postgres_engine) as session, session.begin():
        session.add(UserRow(id=user_id, username=f"terraform-worker-{user_id}"))
        add_test_organization(session, user_id, organization_id)

    async_engine = async_engine_for(postgres_engine)
    sessions = async_sessionmaker(async_engine, expire_on_commit=False)
    connection = AwsCustomerConnection.register(
        connection_id=connection_id,
        organization_id=organization_id,
        role_arn="arn:aws:iam::123456789012:role/DevelopersHub",
        external_id="integration-test-terraform-role-external-id",
        region="us-east-1",
        state_bucket="customer-terraform-state",
        state_key_prefix=f"integration/{organization_id}",
        now=now,
    ).verify(account_id="123456789012", now=now)
    stack = TerraformStack.create(
        stack_id=stack_id,
        organization_id=organization_id,
        connection=connection,
        name=f"test-{stack_id.hex[:12]}",
        configuration=AwsVpsStackConfiguration(
            ssh_public_key="ssh-ed25519 " + "A" * 48,
            management_cidr="1.1.1.1/32",
        ),
        now=now,
    )
    run = TerraformRun.request_plan(run_id=plan_run_id, stack=stack, now=now)

    class FakeTerraformExecutor:
        async def plan(self, _connection, _stack, _run) -> TerraformPlanArtifact:
            checked_out = getattr(async_engine.sync_engine.pool, "checkedout", lambda: 0)
            assert checked_out() == 0
            return TerraformPlanArtifact(
                storage_key=(
                    f"integration/{organization_id}/terraform/{organization_id}/"
                    f"{stack_id}/runs/{plan_run_id}.tfplan"
                ),
                digest="a" * 64,
                summary=("create aws_vpc.customer",),
            )

        async def apply(self, _connection, _stack, _run) -> dict[str, str]:
            checked_out = getattr(async_engine.sync_engine.pool, "checkedout", lambda: 0)
            assert checked_out() == 0
            return {"vpc_id": "vpc-12345678", "database_secret_arn": "arn:aws:secretsmanager"}

    processor = ExecuteTerraformJob(
        SQLAlchemyTerraformExecution(sessions),
        FakeTerraformExecutor(),
    )

    async def execute() -> None:
        async with sessions() as session, session.begin():
            assert await SQLAlchemyAwsCustomerConnectionRepository(session).add(connection)
            assert await SQLAlchemyTerraformStackRepository(session).add(stack)
            assert await SQLAlchemyTerraformRunRepository(session).add(run)

        async with sessions() as session:
            authorization_repository = SQLAlchemyAuthorizationRepository(
                session, SQLAlchemyIdentityUserDirectory(session)
            )
            existing_stack_facts = await authorization_repository.read(
                subject_id=user_id,
                operation=DisconnectTerraformStackCommand(
                    organization_id=organization_id,
                    stack_id=stack_id,
                ),
            )
            cross_tenant_stack_facts = await authorization_repository.read(
                subject_id=user_id,
                operation=DisconnectTerraformStackCommand(
                    organization_id=uuid4(),
                    stack_id=stack_id,
                ),
            )
            assert existing_stack_facts.target_exists is True
            assert existing_stack_facts.organization_id == organization_id
            assert cross_tenant_stack_facts.target_exists is False

        await processor.execute(plan_run_id, TerraformRunStage.PLAN)
        async with sessions() as session, session.begin():
            runs = SQLAlchemyTerraformRunRepository(session)
            planned = await runs.get_for_update(plan_run_id)
            assert planned is not None
            assert planned.status is TerraformRunStatus.PLANNED
            assert planned.plan_summary == ("create aws_vpc.customer",)
            approved = planned.approve(
                actor_id=user_id,
                expected_digest="a" * 64,
                now=planned.updated_at + timedelta(seconds=1),
            )
            await runs.save(approved)

        await processor.execute(plan_run_id, TerraformRunStage.APPLY)
        async with sessions() as session:
            finished_run = await SQLAlchemyTerraformRunRepository(session).get(
                organization_id=organization_id,
                run_id=plan_run_id,
            )
            finished_stack = await SQLAlchemyTerraformStackRepository(session).get(
                organization_id=organization_id,
                stack_id=stack_id,
            )
            assert finished_run is not None
            assert finished_run.status is TerraformRunStatus.SUCCEEDED
            assert finished_run.outputs == {
                "vpc_id": "vpc-12345678",
                "database_secret_arn": "arn:aws:secretsmanager",
            }
            assert finished_stack is not None
            assert finished_stack.status is TerraformStackStatus.READY
            assert finished_stack.active_run_id is None

        await async_engine.dispose()

    asyncio.run(execute())
