"""Persistence for idempotent externally triggered workflow actions."""

from typing import Literal, cast
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.source_control import (
    WorkflowActionRequestAttempt,
    WorkflowActionRequestRepository,
)
from hub.application.shared.errors import ledger_unavailable
from hub.infra.persistence.models.source_control import WorkflowActionRequestRow


class SQLAlchemyWorkflowActionRequestRepository(WorkflowActionRequestRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def reserve_workflow_action(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        actor_id: UUID,
        action: str,
        idempotency_key: str,
        fingerprint: str,
    ) -> WorkflowActionRequestAttempt:
        try:
            inserted_id = await self._session.scalar(
                insert(WorkflowActionRequestRow)
                .values(
                    project_id=project_id,
                    repository_id=repository_id,
                    actor_id=actor_id,
                    action=action,
                    idempotency_key=idempotency_key,
                    fingerprint=fingerprint,
                    state="pending",
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        WorkflowActionRequestRow.project_id,
                        WorkflowActionRequestRow.repository_id,
                        WorkflowActionRequestRow.actor_id,
                        WorkflowActionRequestRow.action,
                        WorkflowActionRequestRow.idempotency_key,
                    ]
                )
                .returning(WorkflowActionRequestRow.id)
            )
            row = await self._session.scalar(
                select(WorkflowActionRequestRow)
                .where(
                    WorkflowActionRequestRow.project_id == project_id,
                    WorkflowActionRequestRow.repository_id == repository_id,
                    WorkflowActionRequestRow.actor_id == actor_id,
                    WorkflowActionRequestRow.action == action,
                    WorkflowActionRequestRow.idempotency_key == idempotency_key,
                )
                .with_for_update()
            )
            if row is None:
                raise ledger_unavailable()
            return WorkflowActionRequestAttempt(
                id=row.id,
                fingerprint=row.fingerprint,
                state=cast(Literal["pending", "completed", "rejected"], row.state),
                run_id=row.run_id,
                created=inserted_id == row.id,
                failure_code=row.failure_code,
                failure_kind=cast(
                    Literal["not_found", "conflict", "invalid", "forbidden"] | None,
                    row.failure_kind,
                ),
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def complete_workflow_action(self, *, request_id: UUID, run_id: str | None) -> bool:
        try:
            row = await self._session.scalar(
                select(WorkflowActionRequestRow)
                .where(WorkflowActionRequestRow.id == request_id)
                .with_for_update()
            )
            if row is None:
                return False
            if row.state == "completed":
                return row.run_id == run_id
            changed = await self._session.execute(
                update(WorkflowActionRequestRow)
                .where(
                    WorkflowActionRequestRow.id == request_id,
                    WorkflowActionRequestRow.state == "pending",
                )
                .values(state="completed", run_id=run_id, completed_at=func.now())
            )
            return bool(changed.rowcount == 1)  # type: ignore[attr-defined]
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def reject_workflow_action(
        self,
        *,
        request_id: UUID,
        failure_code: str,
        failure_kind: Literal["not_found", "conflict", "invalid", "forbidden"],
    ) -> bool:
        try:
            changed = await self._session.execute(
                update(WorkflowActionRequestRow)
                .where(
                    WorkflowActionRequestRow.id == request_id,
                    WorkflowActionRequestRow.state == "pending",
                )
                .values(
                    state="rejected",
                    failure_code=failure_code,
                    failure_kind=failure_kind,
                    completed_at=func.now(),
                )
            )
            return bool(changed.rowcount == 1)  # type: ignore[attr-defined]
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error
