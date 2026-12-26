"""Project-scoped SQL persistence for deployment aggregates."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, and_, cast, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.delivery.deployments.queries import ManagedDeploymentResult
from hub.application.interfaces.delivery import (
    DeploymentLogReader,
    DeploymentReader,
    DeploymentRepository,
    DeploymentRequestAttempt,
)
from hub.application.shared.errors import ledger_unavailable
from hub.domain.delivery.deployment import Deployment, DeploymentCapacity, DeploymentStatus
from hub.domain.resources.capacity import Capacity
from hub.infra.persistence.deployment_mapping import (
    deployment_from_row,
    deployment_row_from_state,
)
from hub.infra.persistence.models.deployments import (
    DeploymentExecutionLogRow,
    DeploymentRow,
)


class SQLAlchemyDeploymentRepository(DeploymentRepository, DeploymentReader, DeploymentLogReader):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        try:
            value = await self._session.scalar(select(func.now()))
            if value is None:
                raise ledger_unavailable()
            return value
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def lock_capacity(self, *, target_id: str, capacity: Capacity) -> DeploymentCapacity:
        try:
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
                                    DeploymentRow.specification["resources"]["cpu_millis"].astext,
                                    BigInteger,
                                )
                            ),
                            0,
                        ),
                        func.coalesce(
                            func.sum(
                                cast(
                                    DeploymentRow.specification["resources"]["memory_bytes"].astext,
                                    BigInteger,
                                )
                            ),
                            0,
                        ),
                    ).where(
                        DeploymentRow.target_id == target_id,
                        DeploymentRow.status.not_in(
                            (DeploymentStatus.CANCELLED.value, DeploymentStatus.DELETED.value)
                        ),
                    )
                )
            ).one()
            return DeploymentCapacity(
                int(active_count),
                int(active_cpu),
                int(active_memory),
                capacity,
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get(self, *, project_id: UUID, deployment_id: UUID) -> Deployment | None:
        try:
            row = await self._session.scalar(
                select(DeploymentRow).where(
                    DeploymentRow.project_id == project_id,
                    DeploymentRow.id == deployment_id,
                )
            )
            return None if row is None else deployment_from_row(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_result(
        self, *, project_id: UUID, deployment_id: UUID
    ) -> ManagedDeploymentResult | None:
        try:
            row = await self._session.scalar(
                select(DeploymentRow).where(
                    DeploymentRow.project_id == project_id,
                    DeploymentRow.id == deployment_id,
                )
            )
            return None if row is None else self._read_result(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def list_results(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[ManagedDeploymentResult, ...]:
        try:
            statement = select(DeploymentRow).where(
                DeploymentRow.project_id == project_id,
                DeploymentRow.repository_id == repository_id,
            )
            if after is not None:
                created_at, deployment_id = after
                statement = statement.where(
                    or_(
                        DeploymentRow.created_at < created_at,
                        and_(
                            DeploymentRow.created_at == created_at,
                            DeploymentRow.id < deployment_id,
                        ),
                    )
                )
            rows = await self._session.scalars(
                statement.order_by(DeploymentRow.created_at.desc(), DeploymentRow.id.desc()).limit(
                    limit
                )
            )
            return tuple(self._read_result(row) for row in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_logs(
        self, *, project_id: UUID, repository_id: UUID, deployment_id: UUID
    ) -> str | None:
        try:
            content = await self._session.scalar(
                select(DeploymentExecutionLogRow.content)
                .join(DeploymentRow, DeploymentRow.id == DeploymentExecutionLogRow.deployment_id)
                .where(
                    DeploymentRow.project_id == project_id,
                    DeploymentRow.repository_id == repository_id,
                    DeploymentRow.id == deployment_id,
                    DeploymentExecutionLogRow.generation == DeploymentRow.generation,
                )
            )
            if content is not None and not isinstance(content, str):
                raise ValueError("Persisted deployment log content is malformed.")
            return content
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    @staticmethod
    def _read_result(row: DeploymentRow) -> ManagedDeploymentResult:
        artifact = row.artifact
        source_commit_sha = (
            artifact.get("source_commit_sha") if isinstance(artifact, dict) else None
        )
        if not isinstance(source_commit_sha, str):
            raise ValueError("Persisted deployment source revision is malformed.")
        environment_id = row.environment_id or row.project_environment_id
        if environment_id is None:
            raise ValueError("Persisted deployment environment is missing.")
        return ManagedDeploymentResult(
            id=row.id,
            project_id=row.project_id,
            repository_id=row.repository_id,
            environment_id=environment_id,
            build_id=row.build_id,
            source_commit_sha=source_commit_sha,
            status=DeploymentStatus(row.status),
            generation=row.generation,
            attempts=row.attempts,
            created_at=row.created_at,
            started_at=row.started_at,
            ready_at=row.ready_at,
            completed_at=row.completed_at,
            endpoint=row.endpoint_url if row.status == DeploymentStatus.READY.value else None,
            failure_code=row.failure_code,
        )

    async def add(self, deployment: Deployment) -> None:
        try:
            self._session.add(deployment_row_from_state(deployment))
            await self._session.flush()
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def find_idempotent_request(
        self, *, project_id: UUID, requester_id: UUID, kind: str, key: str
    ) -> DeploymentRequestAttempt | None:
        try:
            row = await self._session.scalar(
                select(DeploymentRow).where(
                    DeploymentRow.project_id == project_id,
                    DeploymentRow.requester_id == requester_id,
                    DeploymentRow.request_kind == kind,
                    DeploymentRow.request_key == key,
                )
            )
            if row is None:
                return None
            if row.request_fingerprint is None:
                raise ValueError("Persisted deployment request fingerprint is missing.")
            return DeploymentRequestAttempt(
                deployment=deployment_from_row(row),
                request_fingerprint=row.request_fingerprint,
                replayed=True,
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def add_idempotent_request(
        self,
        *,
        deployment: Deployment,
        requester_id: UUID,
        kind: str,
        key: str,
        request_fingerprint: str,
    ) -> DeploymentRequestAttempt:
        try:
            row = deployment_row_from_state(deployment)
            values = {
                column.key: getattr(row, column.key) for column in DeploymentRow.__table__.columns
            }
            values.update(
                requester_id=requester_id,
                request_kind=kind,
                request_key=key,
                request_fingerprint=request_fingerprint,
            )
            inserted_id = await self._session.scalar(
                insert(DeploymentRow)
                .values(**values)
                .on_conflict_do_nothing(
                    index_elements=[
                        DeploymentRow.project_id,
                        DeploymentRow.requester_id,
                        DeploymentRow.request_kind,
                        DeploymentRow.request_key,
                    ],
                    index_where=DeploymentRow.request_key.is_not(None),
                )
                .returning(DeploymentRow.id)
            )
            if inserted_id is not None:
                return DeploymentRequestAttempt(
                    deployment=deployment,
                    request_fingerprint=request_fingerprint,
                    replayed=False,
                )
            existing = await self.find_idempotent_request(
                project_id=deployment.project_id,
                requester_id=requester_id,
                kind=kind,
                key=key,
            )
            if existing is None:
                raise ledger_unavailable()
            return existing
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def save(self, deployment: Deployment) -> bool:
        try:
            row = await self._session.scalar(
                select(DeploymentRow)
                .where(
                    DeploymentRow.project_id == deployment.project_id,
                    DeploymentRow.id == deployment.id,
                )
                .with_for_update()
            )
            if row is None or row.version + 1 != deployment.version:
                return False
            updated = deployment_row_from_state(deployment)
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
                "provider_reference",
                "project_environment_id",
                "execution_strategy",
                "external_workflow_run_id",
                "next_observation_at",
                "claim_token",
                "claim_expires_at",
                "endpoint_url",
                "routing_reference",
                "failure_code",
            ):
                setattr(row, name, getattr(updated, name))
            await self._session.flush()
            return True
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error
