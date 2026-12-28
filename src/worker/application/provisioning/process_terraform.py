"""Durable customer Terraform plan and apply orchestration."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from hub.application.messages.infrastructure import (
    TerraformExecutionStage,
    TerraformRunRequested,
)
from hub.domain.errors import DomainError
from hub.domain.execution.claim import claim_is_expired
from hub.domain.infrastructure.aws_connection import AwsConnectionStatus
from hub.domain.infrastructure.terraform_run import (
    TerraformRun,
    TerraformRunStage,
    TerraformRunStatus,
)
from worker.application.interfaces.infrastructure import (
    TerraformExecution,
    TerraformExecutor,
    TerraformExecutorError,
)

# The provider adapter allows at most two Terraform commands with 40-minute
# timeouts and bounded output inspection. The claim exceeds that maximum.
_CLAIM_DURATION = timedelta(minutes=100)


class ProcessTerraformRunHandler:
    def __init__(self, execution: TerraformExecution, executor: TerraformExecutor) -> None:
        self._execution = execution
        self._executor = executor

    async def execute(self, run_id: UUID, stage: TerraformRunStage) -> None:
        candidate = await self._execution.load(run_id)
        if candidate is None or candidate.stack is None:
            return
        run, stack, connection = candidate.run, candidate.stack, candidate.connection
        expected_status = (
            TerraformRunStatus.PENDING
            if stage is TerraformRunStage.PLAN
            else TerraformRunStatus.APPROVED
        )
        if run.status is not expected_status:
            return
        now = candidate.observed_at
        if (
            connection is None
            or connection.status is not AwsConnectionStatus.VERIFIED
            or run.stack_revision != stack.revision
        ):
            try:
                stale = run.stale(now=now)
            except DomainError:
                return
            await self._execution.persist(
                expected=run,
                run=stale,
                expected_stack_version=stack.version,
            )
            return

        claim_token = uuid4()
        try:
            if stage is TerraformRunStage.PLAN:
                claimed = run.claim(token=claim_token, now=now, duration=_CLAIM_DURATION)
                applying_stack = None
            else:
                claimed = run.begin_apply(token=claim_token, now=now, duration=_CLAIM_DURATION)
                applying_stack = stack.begin_apply(
                    run_id=run.id,
                    connection=connection,
                    now=now,
                )
        except DomainError:
            return
        if not await self._execution.persist(
            expected=run,
            run=claimed,
            expected_stack_version=stack.version,
            expected_connection_version=(connection.version if connection is not None else None),
            stack=applying_stack,
        ):
            return
        claimed_stack_version = (
            applying_stack.version if applying_stack is not None else stack.version
        )

        try:
            if stage is TerraformRunStage.PLAN:
                plan = await self._executor.plan(connection, stack, run)
                outputs = None
            else:
                plan = None
                outputs = await self._executor.apply(connection, stack, run)
        except TerraformExecutorError as error:
            await self._fail(run_id, claim_token, stage, error.error_code)
            return
        except Exception:
            await self._fail(run_id, claim_token, stage, "execution_failed")
            return

        current = await self._execution.load(run_id)
        if current is None or current.run.claim_token != claim_token:
            return
        if (
            current.stack is None
            or current.stack.version != claimed_stack_version
            or current.stack.revision != current.run.stack_revision
            or current.connection is None
            or connection is None
            or current.connection.version != connection.version
            or current.connection.status is not AwsConnectionStatus.VERIFIED
        ):
            await self._fail(run_id, claim_token, stage, "execution_state_changed")
            return
        try:
            if stage is TerraformRunStage.PLAN:
                assert plan is not None
                completed = current.run.persist_plan(
                    token=claim_token,
                    storage_key=plan.storage_key,
                    plan_digest=plan.digest,
                    summary=plan.summary,
                    now=current.observed_at,
                )
                if current.stack is None:
                    return
                persisted = await self._execution.persist(
                    expected=current.run,
                    run=completed,
                    expected_stack_version=current.stack.version,
                    expected_connection_version=current.connection.version,
                )
                if not persisted:
                    await self._fail(run_id, claim_token, stage, "execution_state_changed")
                return
            if current.stack is None or current.stack.active_run_id != current.run.id:
                return
            assert outputs is not None
            completed = current.run.succeed(
                token=claim_token,
                outputs=outputs,
                now=current.observed_at,
            )
            finished_stack = current.stack.finish_apply(
                run_id=current.run.id,
                succeeded=True,
                now=current.observed_at,
            )
            persisted = await self._execution.persist(
                expected=current.run,
                run=completed,
                expected_stack_version=current.stack.version,
                expected_connection_version=current.connection.version,
                stack=finished_stack,
            )
            if not persisted:
                await self._fail(run_id, claim_token, stage, "execution_state_changed")
        except DomainError:
            return

    async def recover_due(self, *, limit: int = 100) -> int:
        now = await self._execution.current_time()
        run_ids = await self._execution.recoverable_ids(now=now, limit=limit)
        recovered = 0
        for run_id in run_ids:
            candidate = await self._execution.load(run_id)
            if candidate is None or candidate.stack is None:
                continue
            run, stack = candidate.run, candidate.stack
            if run.deadline_at <= now:
                if run.status in {
                    TerraformRunStatus.PENDING,
                    TerraformRunStatus.PLANNED,
                    TerraformRunStatus.APPROVED,
                }:
                    updated = run.stale(now=now)
                    if stack is None:
                        continue
                    did_persist = await self._execution.persist(
                        expected=run,
                        run=updated,
                        expected_stack_version=stack.version,
                    )
                elif run.status in {TerraformRunStatus.RUNNING, TerraformRunStatus.APPLYING}:
                    did_persist = await self._expire_claim(run, now)
                else:
                    continue
                recovered += int(did_persist)
                continue
            if run.status in {TerraformRunStatus.RUNNING, TerraformRunStatus.APPLYING}:
                if not claim_is_expired(claim_expires_at=run.claim_expires_at, now=now):
                    continue
                did_persist = await self._expire_claim(run, now)
                recovered += int(did_persist)
                continue
            if run.status in {TerraformRunStatus.PENDING, TerraformRunStatus.APPROVED}:
                try:
                    rearmed = run.rearm_dispatch(now=now)
                except DomainError:
                    continue
                stage = (
                    TerraformRunStage.PLAN
                    if rearmed.status is TerraformRunStatus.PENDING
                    else TerraformRunStage.APPLY
                )
                message_stage = (
                    TerraformExecutionStage.PLAN
                    if stage is TerraformRunStage.PLAN
                    else TerraformExecutionStage.APPLY
                )
                did_persist = await self._execution.persist(
                    expected=run,
                    run=rearmed,
                    expected_stack_version=stack.version,
                    message=TerraformRunRequested(
                        rearmed.id,
                        message_stage,
                        rearmed.dispatch_generation,
                    ),
                    available_at=now,
                )
                recovered += int(did_persist)
        return recovered

    async def _expire_claim(self, run: TerraformRun, now: datetime) -> bool:
        if run.claim_token is None:
            return False
        stage = (
            TerraformRunStage.PLAN
            if run.status is TerraformRunStatus.RUNNING
            else TerraformRunStage.APPLY
        )
        return await self._fail(run.id, run.claim_token, stage, "execution_interrupted")

    async def _fail(
        self,
        run_id: UUID,
        claim_token: UUID,
        stage: TerraformRunStage,
        error_code: str,
    ) -> bool:
        current = await self._execution.load(run_id)
        if current is None or current.run.claim_token != claim_token or current.stack is None:
            return False
        try:
            failed = current.run.fail(
                token=claim_token,
                error_code=error_code,
                now=current.observed_at,
            )
            failed_stack = None
            if stage is TerraformRunStage.APPLY and current.stack is not None:
                if current.stack.active_run_id == current.run.id:
                    failed_stack = current.stack.finish_apply(
                        run_id=current.run.id,
                        succeeded=False,
                        now=current.observed_at,
                    )
        except DomainError:
            return False
        persisted = await self._execution.persist(
            expected=current.run,
            run=failed,
            expected_stack_version=current.stack.version,
            expected_connection_version=(
                current.connection.version if current.connection is not None else None
            ),
            stack=failed_stack,
        )
        return persisted
