"""Persistence adapters for terraform aggregates."""

from dataclasses import asdict
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.infrastructure import (
    TerraformRunRepository,
    TerraformStackRepository,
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
from hub.infra.persistence.models.infrastructure import (
    TerraformRunRow,
    TerraformStackRow,
)


class SQLAlchemyTerraformStackRepository(TerraformStackRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        return datetime.now(UTC)

    async def add(self, stack: TerraformStack) -> bool:
        result = await self._session.execute(
            insert(TerraformStackRow)
            .values(**_stack_values(stack))
            .on_conflict_do_nothing(constraint="uq_terraform_stack_name")
            .returning(TerraformStackRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def get(self, *, organization_id: UUID, stack_id: UUID) -> TerraformStack | None:
        row = await self._session.scalar(
            select(TerraformStackRow).where(
                TerraformStackRow.organization_id == organization_id,
                TerraformStackRow.id == stack_id,
            )
        )
        return None if row is None else _terraform_stack(row)

    async def get_for_update(
        self, *, organization_id: UUID, stack_id: UUID
    ) -> TerraformStack | None:
        row = await self._session.scalar(
            select(TerraformStackRow)
            .where(
                TerraformStackRow.organization_id == organization_id,
                TerraformStackRow.id == stack_id,
            )
            .with_for_update()
        )
        return None if row is None else _terraform_stack(row)

    async def list(
        self,
        *,
        organization_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[TerraformStack, ...]:
        statement = select(TerraformStackRow).where(
            TerraformStackRow.organization_id == organization_id
        )
        if after is not None:
            created_at, stack_id = after
            statement = statement.where(
                or_(
                    TerraformStackRow.created_at > created_at,
                    and_(
                        TerraformStackRow.created_at == created_at,
                        TerraformStackRow.id > stack_id,
                    ),
                )
            )
        rows = await self._session.scalars(
            statement.order_by(TerraformStackRow.created_at, TerraformStackRow.id).limit(limit)
        )
        return tuple(_terraform_stack(row) for row in rows)

    async def save(self, stack: TerraformStack, *, expected_version: int) -> bool:
        result = await self._session.execute(
            update(TerraformStackRow)
            .where(
                TerraformStackRow.id == stack.id,
                TerraformStackRow.organization_id == stack.organization_id,
                TerraformStackRow.version == expected_version,
            )
            .values(
                status=stack.status.value,
                version=stack.version,
                active_run_id=stack.active_run_id,
                updated_at=stack.updated_at,
            )
            .returning(TerraformStackRow.id)
        )
        return result.scalar_one_or_none() is not None


def _stack_values(stack: TerraformStack) -> dict[str, object]:
    return {
        "id": stack.id,
        "organization_id": stack.organization_id,
        "connection_id": stack.connection_id,
        "name": stack.name,
        "blueprint": stack.blueprint,
        "blueprint_version": stack.blueprint_version,
        "configuration": asdict(stack.configuration),
        "status": stack.status.value,
        "revision": stack.revision,
        "version": stack.version,
        "active_run_id": stack.active_run_id,
        "created_at": stack.created_at,
        "updated_at": stack.updated_at,
    }


def _terraform_stack(row: TerraformStackRow) -> TerraformStack:
    raw_configuration = row.configuration
    return TerraformStack(
        id=row.id,
        organization_id=row.organization_id,
        connection_id=row.connection_id,
        name=row.name,
        blueprint=row.blueprint,
        blueprint_version=row.blueprint_version,
        configuration=AwsVpsStackConfiguration(
            ssh_public_key=cast(str, raw_configuration["ssh_public_key"]),
            management_cidr=cast(str, raw_configuration["management_cidr"]),
            network_cidr=cast(str, raw_configuration["network_cidr"]),
            instance_type=cast(str, raw_configuration["instance_type"]),
            database_storage_gib=cast(int, raw_configuration["database_storage_gib"]),
        ),
        status=TerraformStackStatus(row.status),
        revision=row.revision,
        version=row.version,
        active_run_id=row.active_run_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SQLAlchemyTerraformRunRepository(TerraformRunRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        return datetime.now(UTC)

    async def add(self, run: TerraformRun) -> bool:
        result = await self._session.execute(
            insert(TerraformRunRow)
            .values(**_run_values(run))
            .on_conflict_do_nothing(
                index_elements=[TerraformRunRow.organization_id, TerraformRunRow.stack_id],
                index_where=text(
                    "status IN ('pending', 'running', 'planned', 'approved', 'applying')"
                ),
            )
            .returning(TerraformRunRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def get(self, *, organization_id: UUID, run_id: UUID) -> TerraformRun | None:
        row = await self._session.scalar(
            select(TerraformRunRow).where(
                TerraformRunRow.organization_id == organization_id,
                TerraformRunRow.id == run_id,
            )
        )
        return None if row is None else _terraform_run(row)

    async def get_for_update(self, run_id: UUID) -> TerraformRun | None:
        row = await self._session.scalar(
            select(TerraformRunRow).where(TerraformRunRow.id == run_id).with_for_update()
        )
        return None if row is None else _terraform_run(row)

    async def get_active_for_stack(
        self, *, organization_id: UUID, stack_id: UUID
    ) -> TerraformRun | None:
        row = await self._session.scalar(
            select(TerraformRunRow)
            .where(
                TerraformRunRow.organization_id == organization_id,
                TerraformRunRow.stack_id == stack_id,
                TerraformRunRow.status.in_(
                    (
                        TerraformRunStatus.PENDING.value,
                        TerraformRunStatus.RUNNING.value,
                        TerraformRunStatus.PLANNED.value,
                        TerraformRunStatus.APPROVED.value,
                        TerraformRunStatus.APPLYING.value,
                    )
                ),
            )
            .order_by(TerraformRunRow.created_at.desc())
        )
        return None if row is None else _terraform_run(row)

    async def list_for_stack(
        self,
        *,
        organization_id: UUID,
        stack_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[TerraformRun, ...]:
        statement = select(TerraformRunRow).where(
            TerraformRunRow.organization_id == organization_id,
            TerraformRunRow.stack_id == stack_id,
        )
        if after is not None:
            created_at, run_id = after
            statement = statement.where(
                or_(
                    TerraformRunRow.created_at < created_at,
                    and_(TerraformRunRow.created_at == created_at, TerraformRunRow.id < run_id),
                )
            )
        rows = await self._session.scalars(
            statement.order_by(TerraformRunRow.created_at.desc(), TerraformRunRow.id.desc()).limit(
                limit
            )
        )
        return tuple(_terraform_run(row) for row in rows)

    async def save(self, run: TerraformRun) -> None:
        result = await self._session.execute(
            update(TerraformRunRow)
            .where(TerraformRunRow.id == run.id)
            .values(**_run_values(run, include_identity=False))
            .returning(TerraformRunRow.id)
        )
        if result.scalar_one_or_none() is None:
            raise RuntimeError("Terraform run disappeared while locked")


def _run_values(run: TerraformRun, *, include_identity: bool = True) -> dict[str, object]:
    values: dict[str, object] = {
        "stack_revision": run.stack_revision,
        "status": run.status.value,
        "attempts": run.attempts,
        "dispatch_generation": run.dispatch_generation,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "deadline_at": run.deadline_at,
        "claim_token": run.claim_token,
        "claim_expires_at": run.claim_expires_at,
        "plan_digest": run.plan_digest,
        "plan_storage_key": run.plan_storage_key,
        "plan_summary": list(run.plan_summary) if run.plan_summary is not None else None,
        "approved_by": run.approved_by,
        "approved_at": run.approved_at,
        "outputs": run.outputs,
        "completed_at": run.completed_at,
        "error_code": run.error_code,
    }
    if include_identity:
        values.update(
            {"id": run.id, "organization_id": run.organization_id, "stack_id": run.stack_id}
        )
    return values


def _terraform_run(row: TerraformRunRow) -> TerraformRun:
    return TerraformRun(
        id=row.id,
        organization_id=row.organization_id,
        stack_id=row.stack_id,
        stack_revision=row.stack_revision,
        status=TerraformRunStatus(row.status),
        attempts=row.attempts,
        dispatch_generation=row.dispatch_generation,
        created_at=row.created_at,
        updated_at=row.updated_at,
        deadline_at=row.deadline_at,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
        plan_digest=row.plan_digest,
        plan_storage_key=row.plan_storage_key,
        plan_summary=tuple(row.plan_summary) if row.plan_summary is not None else None,
        approved_by=row.approved_by,
        approved_at=row.approved_at,
        outputs=row.outputs,
        completed_at=row.completed_at,
        error_code=row.error_code,
    )
