"""Durable customer Terraform plan and apply execution."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.interfaces.infrastructure import (
    TerraformExecutor,
    TerraformExecutorError,
)
from hub.domain.errors import DomainError
from hub.domain.infrastructure.aws_connection import (
    AwsConnectionStatus,
)
from hub.domain.infrastructure.terraform_run import (
    TerraformRun,
    TerraformRunStage,
    TerraformRunStatus,
)
from hub.infra.persistence.models.infrastructure import TerraformRunRow
from hub.infra.persistence.outbox import enqueue_terraform_run
from hub.infra.persistence.repositories.infrastructure.aws_connection import (
    SQLAlchemyAwsCustomerConnectionRepository,
)
from hub.infra.persistence.repositories.infrastructure.terraform import (
    SQLAlchemyTerraformRunRepository,
    SQLAlchemyTerraformStackRepository,
)

# A plan/apply can perform two Terraform commands, each with a 40-minute
# timeout, followed by a bounded output inspection. Keep the claim longer than
# that maximum so recovery cannot fail an operation while its worker is active.
_CLAIM_DURATION = timedelta(minutes=100)


class TerraformRunProcessor:
    """Claim and persist short state transitions around external Terraform calls."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        executor: TerraformExecutor,
    ) -> None:
        self._sessions = sessions
        self._executor = executor

    async def process(self, run_id: UUID, stage: TerraformRunStage) -> None:
        claim_token = uuid4()
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            runs = SQLAlchemyTerraformRunRepository(session)
            run_row = await session.scalar(
                select(TerraformRunRow).where(TerraformRunRow.id == run_id)
            )
            if run_row is None:
                return
            stacks = SQLAlchemyTerraformStackRepository(session)
            stack = await stacks.get_for_update(
                organization_id=run_row.organization_id, stack_id=run_row.stack_id
            )
            if stack is None:
                return
            connections = SQLAlchemyAwsCustomerConnectionRepository(session)
            connection = await connections.get_for_update(
                organization_id=run_row.organization_id,
                connection_id=stack.connection_id,
            )
            run = await runs.get_for_update(run_id)
            if (
                run is None
                or run.organization_id != run_row.organization_id
                or run.stack_id != stack.id
            ):
                return
            expected_status = (
                TerraformRunStatus.PENDING
                if stage is TerraformRunStage.PLAN
                else TerraformRunStatus.APPROVED
            )
            if run.status is not expected_status:
                return
            if connection is None or connection.status is not AwsConnectionStatus.VERIFIED:
                await self._mark_stale(runs, run, now)
                return
            if run.stack_revision != stack.revision:
                await self._mark_stale(runs, run, now)
                return
            if stage is TerraformRunStage.PLAN:
                claimed = run.claim(token=claim_token, now=now, duration=_CLAIM_DURATION)
            else:
                claimed = run.begin_apply(token=claim_token, now=now, duration=_CLAIM_DURATION)
                applying_stack = stack.begin_apply(run_id=run.id, connection=connection, now=now)
                if not await stacks.save(applying_stack, expected_version=stack.version):
                    return
            await runs.save(claimed)

        try:
            if stage is TerraformRunStage.PLAN:
                plan = await self._executor.plan(connection, stack, run)
            else:
                plan = None
                outputs = await self._executor.apply(connection, stack, run)
        except TerraformExecutorError as error:
            await self._persist_failure(run_id, claim_token, stage, error.error_code)
            return
        except Exception:
            await self._persist_failure(run_id, claim_token, stage, "execution_failed")
            return

        completed_at = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            runs = SQLAlchemyTerraformRunRepository(session)
            row = await session.scalar(select(TerraformRunRow).where(TerraformRunRow.id == run_id))
            if row is None:
                return
            stacks = SQLAlchemyTerraformStackRepository(session)
            current_stack = await stacks.get_for_update(
                organization_id=row.organization_id, stack_id=row.stack_id
            )
            if current_stack is None:
                return
            connections = SQLAlchemyAwsCustomerConnectionRepository(session)
            await connections.get_for_update(
                organization_id=row.organization_id,
                connection_id=current_stack.connection_id,
            )
            current = await runs.get_for_update(run_id)
            if current is None or current.claim_token != claim_token:
                return
            try:
                if stage is TerraformRunStage.PLAN:
                    assert plan is not None
                    completed = current.persist_plan(
                        token=claim_token,
                        storage_key=plan.storage_key,
                        plan_digest=plan.digest,
                        summary=plan.summary,
                        now=completed_at,
                    )
                    await runs.save(completed)
                    return
                completed = current.succeed(
                    token=claim_token,
                    outputs=outputs,
                    now=completed_at,
                )
                finished_stack = current_stack.finish_apply(
                    run_id=current.id, succeeded=True, now=completed_at
                )
                if await stacks.save(finished_stack, expected_version=current_stack.version):
                    await runs.save(completed)
            except DomainError:
                return

    async def _persist_failure(
        self, run_id: UUID, claim_token: UUID, stage: TerraformRunStage, error_code: str
    ) -> None:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            runs = SQLAlchemyTerraformRunRepository(session)
            if stage is TerraformRunStage.APPLY:
                row = await session.scalar(
                    select(TerraformRunRow).where(TerraformRunRow.id == run_id)
                )
                if row is None:
                    return
                stacks = SQLAlchemyTerraformStackRepository(session)
                stack = await stacks.get_for_update(
                    organization_id=row.organization_id, stack_id=row.stack_id
                )
                if stack is None:
                    return
                connections = SQLAlchemyAwsCustomerConnectionRepository(session)
                await connections.get_for_update(
                    organization_id=row.organization_id,
                    connection_id=stack.connection_id,
                )
            run = await runs.get_for_update(run_id)
            if run is None or run.claim_token != claim_token:
                return
            await self._fail_locked(session, runs, run, claim_token, error_code, stage, now)

    async def _fail_locked(
        self,
        session: AsyncSession,
        runs: SQLAlchemyTerraformRunRepository,
        run: TerraformRun,
        claim_token: UUID,
        error_code: str,
        stage: TerraformRunStage,
        now: datetime,
    ) -> None:
        try:
            failed = run.fail(token=claim_token, error_code=error_code, now=now)
        except DomainError:
            return
        await runs.save(failed)
        if stage is TerraformRunStage.APPLY:
            stacks = SQLAlchemyTerraformStackRepository(session)
            stack = await stacks.get_for_update(
                organization_id=run.organization_id, stack_id=run.stack_id
            )
            if stack is not None and stack.active_run_id == run.id:
                failed_stack = stack.finish_apply(run_id=run.id, succeeded=False, now=now)
                await stacks.save(failed_stack, expected_version=stack.version)

    async def _mark_stale(
        self, runs: SQLAlchemyTerraformRunRepository, run: TerraformRun, now: datetime
    ) -> None:
        await runs.save(run.stale(now=now))

    async def recover_due(self) -> None:
        """Rearm durable work and close expired claims without repeating an apply."""
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            rows = list(
                (
                    await session.scalars(
                        select(TerraformRunRow)
                        .where(
                            TerraformRunRow.status.in_(
                                (
                                    TerraformRunStatus.PENDING.value,
                                    TerraformRunStatus.RUNNING.value,
                                    TerraformRunStatus.PLANNED.value,
                                    TerraformRunStatus.APPROVED.value,
                                    TerraformRunStatus.APPLYING.value,
                                )
                            ),
                            or_(
                                TerraformRunRow.status.in_(
                                    (
                                        TerraformRunStatus.PENDING.value,
                                        TerraformRunStatus.APPROVED.value,
                                    )
                                ),
                                TerraformRunRow.claim_expires_at <= now,
                                TerraformRunRow.deadline_at <= now,
                            ),
                        )
                        .order_by(TerraformRunRow.created_at)
                        .limit(100)
                    )
                ).all()
            )
            runs = SQLAlchemyTerraformRunRepository(session)
            stacks = SQLAlchemyTerraformStackRepository(session)
            connections = SQLAlchemyAwsCustomerConnectionRepository(session)
            for candidate in rows:
                stack = await stacks.get_for_update(
                    organization_id=candidate.organization_id,
                    stack_id=candidate.stack_id,
                )
                if stack is None:
                    continue
                await connections.get_for_update(
                    organization_id=candidate.organization_id,
                    connection_id=stack.connection_id,
                )
                run = await runs.get_for_update(candidate.id)
                if run is None:
                    continue
                if run.deadline_at <= now:
                    if run.status in {
                        TerraformRunStatus.PENDING,
                        TerraformRunStatus.PLANNED,
                        TerraformRunStatus.APPROVED,
                    }:
                        await runs.save(run.stale(now=now))
                    elif run.status in {
                        TerraformRunStatus.RUNNING,
                        TerraformRunStatus.APPLYING,
                    }:
                        await self._expire_claim(session, runs, run, now)
                    continue
                if run.status in {TerraformRunStatus.RUNNING, TerraformRunStatus.APPLYING}:
                    if run.claim_expires_at is None or run.claim_expires_at > now:
                        continue
                    await self._expire_claim(session, runs, run, now)
                    continue
                if run.status in {TerraformRunStatus.PENDING, TerraformRunStatus.APPROVED}:
                    rearmed = run.rearm_dispatch(now=now)
                    await runs.save(rearmed)
                    stage = (
                        TerraformRunStage.PLAN
                        if rearmed.status is TerraformRunStatus.PENDING
                        else TerraformRunStage.APPLY
                    )
                    await enqueue_terraform_run(
                        session,
                        rearmed.id,
                        stage=stage,
                        dispatch_generation=rearmed.dispatch_generation,
                        available_at=now,
                    )

    async def _expire_claim(
        self,
        session: AsyncSession,
        runs: SQLAlchemyTerraformRunRepository,
        run: TerraformRun,
        now: datetime,
    ) -> None:
        if run.claim_token is None:
            return
        stage = (
            TerraformRunStage.PLAN
            if run.status is TerraformRunStatus.RUNNING
            else TerraformRunStage.APPLY
        )
        await self._fail_locked(
            session,
            runs,
            run,
            run.claim_token,
            "execution_interrupted",
            stage,
            now,
        )
