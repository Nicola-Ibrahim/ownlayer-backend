"""Terraform plan and apply execution lifecycle."""

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError
from hub.domain.infrastructure.terraform_stack import (
    TerraformStack,
    TerraformStackStatus,
)

_PLAN_KEY = re.compile(r"[a-zA-Z0-9!_.*'()/=-]+(?:/[a-zA-Z0-9!_.*'()/=-]+)*\Z")


def _aware(value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("Terraform run lifecycle times must be timezone-aware.")


class TerraformRunStatus(StrEnum):
    PENDING = "pending"
    PLANNED = "planned"
    APPROVED = "approved"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STALE = "stale"


class TerraformRunStage(StrEnum):
    PLAN = "plan"
    APPLY = "apply"


@dataclass(frozen=True, slots=True)
class TerraformRun:
    id: UUID
    organization_id: UUID
    stack_id: UUID
    stack_revision: int
    status: TerraformRunStatus
    attempts: int
    created_at: datetime
    updated_at: datetime
    deadline_at: datetime
    dispatch_generation: int = 0
    plan_digest: str | None = None
    plan_storage_key: str | None = None
    plan_summary: tuple[str, ...] | None = None
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    outputs: dict[str, str] | None = None
    completed_at: datetime | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID) for value in (self.id, self.organization_id, self.stack_id)
        ):
            raise DomainError("Terraform run identity is invalid.")
        if not isinstance(self.status, TerraformRunStatus):
            raise DomainError("Terraform run status is invalid.")
        if (
            isinstance(self.stack_revision, bool)
            or not isinstance(self.stack_revision, int)
            or self.stack_revision < 1
        ):
            raise DomainError("Terraform run stack revision is invalid.")
        if (
            isinstance(self.attempts, bool)
            or not isinstance(self.attempts, int)
            or not 0 <= self.attempts <= 5
        ):
            raise DomainError("Terraform run attempt count is invalid.")
        if (
            isinstance(self.dispatch_generation, bool)
            or not isinstance(self.dispatch_generation, int)
            or self.dispatch_generation < 0
        ):
            raise DomainError("Terraform run dispatch generation is invalid.")
        for value in (self.created_at, self.updated_at, self.deadline_at):
            _aware(value)
        if self.deadline_at <= self.created_at or self.updated_at < self.created_at:
            raise DomainError("Terraform run time range is invalid.")
        if self.plan_digest is not None and not re.fullmatch(r"[a-f0-9]{64}", self.plan_digest):
            raise DomainError("Terraform plan digest is invalid.")
        if (self.plan_digest is None) != (self.plan_storage_key is None):
            raise DomainError("Terraform plan artifact state is incomplete.")
        if self.plan_storage_key is not None and not _PLAN_KEY.fullmatch(self.plan_storage_key):
            raise DomainError("Terraform plan storage reference is invalid.")
        if self.status in {TerraformRunStatus.PLANNED, TerraformRunStatus.APPROVED} and (
            self.plan_digest is None or self.plan_summary is None
        ):
            raise DomainError("A planned Terraform run requires its protected plan artifact.")
        if self.plan_summary is not None and (
            len(self.plan_summary) > 500
            or any(not isinstance(line, str) or len(line) > 500 for line in self.plan_summary)
        ):
            raise DomainError("Terraform plan summary exceeds supported bounds.")
        if (self.approved_by is None) != (self.approved_at is None):
            raise DomainError("Terraform plan approval state is incomplete.")
        if self.status is TerraformRunStatus.APPROVED and self.approved_by is None:
            raise DomainError("An approved Terraform plan requires an approver.")
        if self.status in {
            TerraformRunStatus.SUCCEEDED,
        } and (self.plan_digest is None or self.approved_by is None):
            raise DomainError("Terraform apply states require an approved plan.")
        if self.approved_at is not None:
            _aware(self.approved_at)
        terminal = self.status in {
            TerraformRunStatus.SUCCEEDED,
            TerraformRunStatus.FAILED,
            TerraformRunStatus.STALE,
        }
        if terminal != (self.completed_at is not None):
            raise DomainError("Terraform run completion state is inconsistent.")
        if self.completed_at is not None:
            _aware(self.completed_at)
        if self.error_code is not None and not re.fullmatch(
            r"[a-z][a-z0-9_]{0,79}", self.error_code
        ):
            raise DomainError("Terraform run error code is invalid.")
        if (self.status is TerraformRunStatus.FAILED) != (self.error_code is not None):
            raise DomainError("Terraform run failure state is inconsistent.")
        if self.outputs is not None:
            allowed_outputs = {
                "vpc_id",
                "instance_id",
                "public_ip",
                "database_endpoint",
                "database_secret_arn",
            }
            if not self.outputs or any(
                key not in allowed_outputs or not isinstance(value, str) or len(value) > 1024
                for key, value in self.outputs.items()
            ):
                raise DomainError("Terraform outputs are invalid.")
        if (self.status is TerraformRunStatus.SUCCEEDED) != (self.outputs is not None):
            raise DomainError("Terraform run output state is inconsistent.")

    @classmethod
    def request_plan(cls, *, run_id: UUID, stack: TerraformStack, now: datetime) -> TerraformRun:
        _aware(now)
        if stack.status in {TerraformStackStatus.APPLYING, TerraformStackStatus.DISCONNECTED}:
            raise DomainError("Terraform stack cannot be planned in its current state.")
        return cls(
            id=run_id,
            organization_id=stack.organization_id,
            stack_id=stack.id,
            stack_revision=stack.revision,
            status=TerraformRunStatus.PENDING,
            attempts=0,
            created_at=now,
            updated_at=now,
            deadline_at=now + timedelta(hours=2),
        )

    def approve(self, *, actor_id: UUID, expected_digest: str, now: datetime) -> TerraformRun:
        _aware(now)
        if (
            self.status is TerraformRunStatus.APPROVED
            and self.plan_digest == expected_digest
            and self.approved_by == actor_id
            and self.deadline_at > now
        ):
            return self
        if (
            self.status is not TerraformRunStatus.PLANNED
            or self.plan_digest != expected_digest
            or self.deadline_at <= now
            or not isinstance(actor_id, UUID)
        ):
            raise DomainError("Terraform plan is no longer available for approval.")
        return replace(
            self,
            status=TerraformRunStatus.APPROVED,
            approved_by=actor_id,
            approved_at=now,
            updated_at=now,
        )

    def apply_worker_plan_result(
        self,
        *,
        generation: int,
        stack_revision: int,
        connection_version: int,
        attempt: int,
        plan_digest: str,
        plan_storage_key: str,
        summary: tuple[str, ...],
        now: datetime,
    ) -> TerraformRun:
        _aware(now)
        if (
            self.status is not TerraformRunStatus.PENDING
            or generation != self.dispatch_generation
            or stack_revision != self.stack_revision
            or connection_version < 0
            or isinstance(attempt, bool)
            or not isinstance(attempt, int)
            or not 1 <= attempt <= 5
            or now < self.created_at
        ):
            raise DomainError("Terraform plan result is stale or invalid.")
        if not _PLAN_KEY.fullmatch(plan_storage_key) or not re.fullmatch(
            r"[a-f0-9]{64}", plan_digest
        ):
            raise DomainError("Terraform plan artifact reference is invalid.")
        if len(summary) > 500 or any(
            not isinstance(line, str) or len(line) > 500 for line in summary
        ):
            raise DomainError("Terraform plan summary exceeds supported bounds.")
        return replace(
            self,
            status=TerraformRunStatus.PLANNED,
            attempts=attempt,
            plan_digest=plan_digest,
            plan_storage_key=plan_storage_key,
            plan_summary=summary,
            updated_at=now,
        )

    def apply_worker_apply_result(
        self,
        *,
        generation: int,
        stack_revision: int,
        connection_version: int,
        attempt: int,
        expected_digest: str,
        outputs: dict[str, str],
        now: datetime,
    ) -> TerraformRun:
        _aware(now)
        if (
            self.status is not TerraformRunStatus.APPROVED
            or generation != self.dispatch_generation
            or stack_revision != self.stack_revision
            or connection_version < 0
            or isinstance(attempt, bool)
            or not isinstance(attempt, int)
            or not 1 <= attempt <= 5
            or self.plan_digest != expected_digest
            or self.approved_by is None
            or now < self.created_at
        ):
            raise DomainError("Terraform apply result is stale or not approved.")
        allowed_outputs = {
            "vpc_id",
            "instance_id",
            "public_ip",
            "database_endpoint",
            "database_secret_arn",
        }
        if not outputs or any(
            key not in allowed_outputs or not isinstance(value, str) or len(value) > 1024
            for key, value in outputs.items()
        ):
            raise DomainError("Terraform outputs are invalid.")
        return replace(
            self,
            status=TerraformRunStatus.SUCCEEDED,
            attempts=min(5, self.attempts + attempt),
            outputs=dict(outputs),
            updated_at=now,
            completed_at=now,
        )

    def apply_worker_failure(
        self,
        *,
        generation: int,
        stack_revision: int,
        stage: TerraformRunStage,
        attempt: int,
        error_code: str,
        now: datetime,
    ) -> TerraformRun:
        _aware(now)
        expected_status = (
            TerraformRunStatus.PENDING
            if stage is TerraformRunStage.PLAN
            else TerraformRunStatus.APPROVED
        )
        if (
            self.status is not expected_status
            or generation != self.dispatch_generation
            or stack_revision != self.stack_revision
            or isinstance(attempt, bool)
            or not isinstance(attempt, int)
            or not 0 <= attempt <= 5
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", error_code)
            or now < self.created_at
        ):
            raise DomainError("Terraform failure result is stale or invalid.")
        return replace(
            self,
            status=TerraformRunStatus.FAILED,
            attempts=min(5, self.attempts + attempt),
            error_code=error_code,
            updated_at=now,
            completed_at=now,
        )

    def stale(self, *, now: datetime) -> TerraformRun:
        _aware(now)
        if self.status not in {
            TerraformRunStatus.PENDING,
            TerraformRunStatus.PLANNED,
            TerraformRunStatus.APPROVED,
        }:
            raise DomainError("An executing Terraform run cannot be marked stale.")
        return replace(
            self,
            status=TerraformRunStatus.STALE,
            updated_at=now,
            completed_at=now,
            plan_storage_key=None,
            plan_digest=None,
            plan_summary=None,
            approved_by=None,
            approved_at=None,
        )

    def rearm_dispatch(self, *, now: datetime) -> TerraformRun:
        _aware(now)
        if self.status not in {TerraformRunStatus.PENDING, TerraformRunStatus.APPROVED}:
            raise DomainError("Only queued Terraform stages can be redispatched.")
        if self.deadline_at <= now:
            raise DomainError("An expired Terraform run cannot be redispatched.")
        return replace(
            self,
            dispatch_generation=self.dispatch_generation + 1,
            updated_at=now,
        )
