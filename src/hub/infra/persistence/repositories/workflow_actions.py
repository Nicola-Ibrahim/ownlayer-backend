"""Persistence for idempotent externally triggered workflow actions."""

from typing import Literal, cast
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.source_control import (
    WorkflowActionRequestAttempt,
    WorkflowActionRequestRepository,
)
from hub.infra.persistence.models.source_control import WorkflowActionRequestRow
from shared.db.errors import DatabaseFailure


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
        await self._session.execute(
            update(WorkflowActionRequestRow)
            .where(
                WorkflowActionRequestRow.project_id == project_id,
                WorkflowActionRequestRow.repository_id == repository_id,
                WorkflowActionRequestRow.actor_id == actor_id,
                WorkflowActionRequestRow.action == action,
                WorkflowActionRequestRow.idempotency_key == idempotency_key,
                WorkflowActionRequestRow.state == "pending",
                WorkflowActionRequestRow.created_at < func.now() - text("interval '2 minutes'"),
            )
            .values(state="uncertain", completed_at=func.now())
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
            raise DatabaseFailure("unexpected")
        return WorkflowActionRequestAttempt(
            id=row.id,
            fingerprint=row.fingerprint,
            state=cast(Literal["pending", "completed", "rejected", "uncertain"], row.state),
            run_id=row.run_id,
            created=inserted_id == row.id,
            failure_code=row.failure_code,
            failure_kind=cast(
                Literal["not_found", "conflict", "invalid", "forbidden"] | None,
                row.failure_kind,
            ),
        )

    async def complete_workflow_action(self, *, request_id: UUID, run_id: str | None) -> bool:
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
                WorkflowActionRequestRow.state.in_(("pending", "uncertain")),
            )
            .values(state="completed", run_id=run_id, completed_at=func.now())
        )
        return bool(changed.rowcount == 1)  # type: ignore[attr-defined]

    async def mark_workflow_action_uncertain(self, *, request_id: UUID) -> bool:
        changed = await self._session.execute(
            update(WorkflowActionRequestRow)
            .where(
                WorkflowActionRequestRow.id == request_id,
                WorkflowActionRequestRow.state.in_(("pending", "uncertain")),
            )
            .values(state="uncertain", completed_at=func.now())
        )
        return bool(changed.rowcount == 1)  # type: ignore[attr-defined]

    async def reject_workflow_action(
        self,
        *,
        request_id: UUID,
        failure_code: str,
        failure_kind: Literal["not_found", "conflict", "invalid", "forbidden"],
    ) -> bool:
        changed = await self._session.execute(
            update(WorkflowActionRequestRow)
            .where(
                WorkflowActionRequestRow.id == request_id,
                WorkflowActionRequestRow.state.in_(("pending", "uncertain")),
            )
            .values(
                state="rejected",
                failure_code=failure_code,
                failure_kind=failure_kind,
                completed_at=func.now(),
            )
        )
        return bool(changed.rowcount == 1)  # type: ignore[attr-defined]
