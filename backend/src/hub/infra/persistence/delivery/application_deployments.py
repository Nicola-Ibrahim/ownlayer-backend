"""Project-scoped SQL persistence for deployment aggregates."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, and_, cast, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.delivery.deployments.get_application_deployment import (
    GetApplicationDeploymentResult,
)
from hub.application.interfaces.delivery import (
    ApplicationDeploymentRepository,
    ApplicationDeploymentRequestAttempt,
)
from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentCapacity,
    ApplicationDeploymentStatus,
)
from hub.domain.resources.capacity import Capacity
from hub.infra.persistence.delivery.application_deployment_models import (
    ApplicationDeploymentExecutionLogRow,
    ApplicationDeploymentRow,
)
from hub.infra.persistence.delivery.mapping import (
    application_deployment_from_row,
    application_deployment_row_from_state,
)
from shared.db.database_time import database_now
from shared.db.errors import DatabaseFailure


class SQLAlchemyApplicationDeploymentRepository(ApplicationDeploymentRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        return await database_now(self._session)

    async def lock_capacity(
        self, *, target_id: str, capacity: Capacity
    ) -> ApplicationDeploymentCapacity:
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:target_key))"),
            {"target_key": f"devhub-deployment-capacity:{target_id}"},
        )
        active_count, active_cpu, active_memory = (
            await self._session.execute(
                select(
                    func.count(),
                    func.coalesce(
                        func.sum(
                            cast(
                                ApplicationDeploymentRow.specification["resources"][
                                    "cpu_millis"
                                ].astext,
                                BigInteger,
                            )
                        ),
                        0,
                    ),
                    func.coalesce(
                        func.sum(
                            cast(
                                ApplicationDeploymentRow.specification["resources"][
                                    "memory_bytes"
                                ].astext,
                                BigInteger,
                            )
                        ),
                        0,
                    ),
                ).where(
                    ApplicationDeploymentRow.target_id == target_id,
                    ApplicationDeploymentRow.status.not_in(
                        (
                            ApplicationDeploymentStatus.CANCELLED.value,
                            ApplicationDeploymentStatus.DELETED.value,
                        )
                    ),
                )
            )
        ).one()
        return ApplicationDeploymentCapacity(
            int(active_count),
            int(active_cpu),
            int(active_memory),
            capacity,
        )

    async def get(self, *, project_id: UUID, deployment_id: UUID) -> ApplicationDeployment | None:
        row = await self._session.scalar(
            select(ApplicationDeploymentRow).where(
                ApplicationDeploymentRow.project_id == project_id,
                ApplicationDeploymentRow.id == deployment_id,
            )
        )
        return None if row is None else application_deployment_from_row(row)

    async def get_for_execution_context(
        self, *, deployment_id: UUID
    ) -> ApplicationDeployment | None:
        row = await self._session.scalar(
            select(ApplicationDeploymentRow).where(ApplicationDeploymentRow.id == deployment_id)
        )
        return None if row is None else application_deployment_from_row(row)

    async def get_result(
        self, *, project_id: UUID, deployment_id: UUID
    ) -> GetApplicationDeploymentResult | None:
        row = await self._session.scalar(
            select(ApplicationDeploymentRow).where(
                ApplicationDeploymentRow.project_id == project_id,
                ApplicationDeploymentRow.id == deployment_id,
            )
        )
        return None if row is None else self._read_result(row)

    async def list_results(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[GetApplicationDeploymentResult, ...]:
        statement = select(ApplicationDeploymentRow).where(
            ApplicationDeploymentRow.project_id == project_id,
            ApplicationDeploymentRow.repository_id == repository_id,
        )
        if after is not None:
            created_at, deployment_id = after
            statement = statement.where(
                or_(
                    ApplicationDeploymentRow.created_at < created_at,
                    and_(
                        ApplicationDeploymentRow.created_at == created_at,
                        ApplicationDeploymentRow.id < deployment_id,
                    ),
                )
            )
        rows = await self._session.scalars(
            statement.order_by(
                ApplicationDeploymentRow.created_at.desc(), ApplicationDeploymentRow.id.desc()
            ).limit(limit)
        )
        return tuple(self._read_result(row) for row in rows)

    async def get_logs(
        self, *, project_id: UUID, repository_id: UUID, deployment_id: UUID
    ) -> str | None:
        content = await self._session.scalar(
            select(ApplicationDeploymentExecutionLogRow.content)
            .join(
                ApplicationDeploymentRow,
                ApplicationDeploymentRow.id == ApplicationDeploymentExecutionLogRow.deployment_id,
            )
            .where(
                ApplicationDeploymentRow.project_id == project_id,
                ApplicationDeploymentRow.repository_id == repository_id,
                ApplicationDeploymentRow.id == deployment_id,
                ApplicationDeploymentExecutionLogRow.generation
                == ApplicationDeploymentRow.generation,
            )
        )
        if content is not None and not isinstance(content, str):
            raise ValueError("Persisted deployment log content is malformed.")
        return content

    @staticmethod
    def _read_result(row: ApplicationDeploymentRow) -> GetApplicationDeploymentResult:
        artifact = row.artifact
        source_commit_sha = (
            artifact.get("source_commit_sha") if isinstance(artifact, dict) else None
        )
        if not isinstance(source_commit_sha, str):
            raise ValueError("Persisted deployment source revision is malformed.")
        environment_id = row.environment_id or row.project_environment_id
        if environment_id is None:
            raise ValueError("Persisted deployment environment is missing.")
        return GetApplicationDeploymentResult(
            id=row.id,
            project_id=row.project_id,
            repository_id=row.repository_id,
            environment_id=environment_id,
            build_id=row.build_id,
            source_commit_sha=source_commit_sha,
            status=ApplicationDeploymentStatus(row.status),
            generation=row.generation,
            attempts=row.attempts,
            created_at=row.created_at,
            started_at=row.started_at,
            ready_at=row.ready_at,
            completed_at=row.completed_at,
            endpoint=row.endpoint_url
            if row.status == ApplicationDeploymentStatus.READY.value
            else None,
            failure_code=row.failure_code,
        )

    async def add(self, deployment: ApplicationDeployment) -> None:
        self._session.add(application_deployment_row_from_state(deployment))
        await self._session.flush()

    async def find_idempotent_request(
        self, *, project_id: UUID, requester_id: UUID, kind: str, key: str
    ) -> ApplicationDeploymentRequestAttempt | None:
        row = await self._session.scalar(
            select(ApplicationDeploymentRow).where(
                ApplicationDeploymentRow.project_id == project_id,
                ApplicationDeploymentRow.requester_id == requester_id,
                ApplicationDeploymentRow.request_kind == kind,
                ApplicationDeploymentRow.request_key == key,
            )
        )
        if row is None:
            return None
        return ApplicationDeploymentRequestAttempt(
            deployment=application_deployment_from_row(row),
            replayed=True,
            request_fingerprint=row.request_fingerprint,
        )

    async def add_idempotent_request(
        self,
        *,
        deployment: ApplicationDeployment,
        requester_id: UUID,
        kind: str,
        key: str,
        request_fingerprint: str | None = None,
    ) -> ApplicationDeploymentRequestAttempt:
        row = application_deployment_row_from_state(deployment)
        values = {
            column.key: getattr(row, column.key)
            for column in ApplicationDeploymentRow.__table__.columns
        }
        values.update(
            requester_id=requester_id,
            request_kind=kind,
            request_key=key,
            request_fingerprint=request_fingerprint,
        )
        inserted_id = await self._session.scalar(
            insert(ApplicationDeploymentRow)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=[
                    ApplicationDeploymentRow.project_id,
                    ApplicationDeploymentRow.requester_id,
                    ApplicationDeploymentRow.request_kind,
                    ApplicationDeploymentRow.request_key,
                ],
                index_where=ApplicationDeploymentRow.request_key.is_not(None),
            )
            .returning(ApplicationDeploymentRow.id)
        )
        if inserted_id is not None:
            return ApplicationDeploymentRequestAttempt(
                deployment=deployment,
                replayed=False,
                request_fingerprint=request_fingerprint,
            )
        existing = await self.find_idempotent_request(
            project_id=deployment.project_id,
            requester_id=requester_id,
            kind=kind,
            key=key,
        )
        if existing is None:
            raise DatabaseFailure(details={"operation": "load_inserted_deployment_request"})
        return existing

    async def save(self, deployment: ApplicationDeployment) -> bool:
        row = await self._session.scalar(
            select(ApplicationDeploymentRow)
            .where(
                ApplicationDeploymentRow.project_id == deployment.project_id,
                ApplicationDeploymentRow.id == deployment.id,
            )
            .with_for_update()
        )
        if row is None or row.version >= deployment.version:
            return False
        updated = application_deployment_row_from_state(deployment)
        for name in (
            "status",
            "generation",
            "version",
            "attempts",
            "started_at",
            "endpoint_observed_at",
            "ready_at",
            "completed_at",
            "deletion_requested_at",
            "deleted_at",
            "project_environment_id",
            "execution_strategy",
            "endpoint_url",
            "routing_reference",
            "failure_code",
        ):
            setattr(row, name, getattr(updated, name))
        await self._session.flush()
        return True

    async def save_execution_result(
        self, deployment: ApplicationDeployment, *, log_content: str | None
    ) -> bool:
        if log_content is not None and (
            not isinstance(log_content, str) or len(log_content.encode("utf-8")) > 65_536
        ):
            return False
        if not await self.save(deployment):
            return False
        if log_content is not None:
            row = await self._session.get(
                ApplicationDeploymentExecutionLogRow, deployment.id, with_for_update=True
            )
            if row is None:
                self._session.add(
                    ApplicationDeploymentExecutionLogRow(
                        deployment_id=deployment.id,
                        generation=deployment.generation,
                        content=log_content,
                    )
                )
            else:
                row.generation = deployment.generation
                row.content = log_content
            await self._session.flush()
        return True
