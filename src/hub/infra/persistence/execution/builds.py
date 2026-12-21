"""Short-transaction build claims, completion and recovery for Taskiq workers."""

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.interfaces.delivery import (
    BuildClaim,
    BuildClaimCandidate,
    BuildExecutionQueue,
    BuildTransitionCandidate,
)
from hub.application.messages.delivery import BuildExecutionRequested
from hub.application.messages.environments import PreviewDeploymentRequested
from hub.application.shared.errors import ledger_unavailable
from hub.domain.delivery.build import Build, BuildExecutionStrategy, BuildStatus
from hub.domain.environments.instance import EnvironmentInstance
from hub.infra.persistence.build_mapping import apply_build_lifecycle, build_from_row
from hub.infra.persistence.environment_mapping import (
    apply_environment_instance_state,
    environment_instance_from_rows,
)
from hub.infra.persistence.models.build import BuildExecutionLogRow, BuildRow
from hub.infra.persistence.models.deployments import EnvironmentInstanceDeploymentRow
from hub.infra.persistence.models.environments import (
    EnvironmentInstanceResourceRow,
    EnvironmentInstanceRow,
)
from hub.infra.persistence.outbox import enqueue_hub_message


class SQLAlchemyBuildExecutionQueue(BuildExecutionQueue):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
    ) -> None:
        self._sessions = sessions

    async def claim_candidate(
        self, *, build_id: UUID, generation: int
    ) -> BuildClaimCandidate | None:
        try:
            async with self._sessions() as session, session.begin():
                now = await self._database_now(session)
                row = await session.scalar(
                    select(BuildRow)
                    .where(
                        BuildRow.id == build_id,
                        BuildRow.generation == generation,
                        BuildRow.execution_strategy == BuildExecutionStrategy.HUB_MANAGED.value,
                        or_(
                            BuildRow.status == BuildStatus.QUEUED.value,
                            and_(
                                BuildRow.status == BuildStatus.RUNNING.value,
                                BuildRow.claim_expires_at <= now,
                            ),
                        ),
                    )
                    .with_for_update(skip_locked=True)
                )
                if row is None:
                    return None
                now = await self._database_now(session)
                build = build_from_row(row)
                if build.status is BuildStatus.RUNNING and (
                    build.claim_expires_at is None or build.claim_expires_at > now
                ):
                    return None
                environment_row = await self._environment_row(session, row, lock=True)
                environment = (
                    None
                    if environment_row is None
                    else await self._environment(session, environment_row)
                )
                return BuildClaimCandidate(build, now, environment)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def persist_claim(
        self,
        *,
        expected: BuildClaimCandidate,
        build: Build,
        environment: EnvironmentInstance | None = None,
    ) -> BuildClaim | None:
        try:
            async with self._sessions() as session, session.begin():
                row = await session.scalar(
                    select(BuildRow)
                    .where(
                        BuildRow.id == expected.build.id,
                        BuildRow.project_id == expected.build.project_id,
                        BuildRow.generation == expected.build.generation,
                    )
                    .with_for_update()
                )
                if row is None or build_from_row(row) != expected.build:
                    return None
                now = await self._database_now(session)
                if build.status is not BuildStatus.RUNNING or build.claim_expires_at is None:
                    return None
                if expected.build.status is BuildStatus.QUEUED:
                    if (
                        build.version != expected.build.version + 1
                        or build.attempts != expected.build.attempts + 1
                        or build.started_at is None
                        or build.provider_reference is None
                    ):
                        return None
                elif (
                    expected.build.status is not BuildStatus.RUNNING
                    or expected.build.claim_expires_at is None
                    or expected.build.claim_expires_at > now
                    or build.version != expected.build.version + 1
                    or build.attempts != expected.build.attempts + 1
                    or build.started_at != expected.build.started_at
                    or build.provider_reference != expected.build.provider_reference
                ):
                    return None
                if (
                    build.claim_expires_at <= now
                    or build.claim_token is None
                    or build.generation != expected.build.generation
                ):
                    return None
                environment_row = None
                if environment is not None:
                    if expected.environment is None or environment.build_id != build.id:
                        return None
                    environment_row = await session.scalar(
                        select(EnvironmentInstanceRow)
                        .where(
                            EnvironmentInstanceRow.project_id == environment.project_id,
                            EnvironmentInstanceRow.id == environment.id,
                        )
                        .with_for_update()
                    )
                    if environment_row is None:
                        return None
                    current_environment = await self._environment(session, environment_row)
                    if (
                        current_environment != expected.environment
                        or environment.version != current_environment.version + 1
                    ):
                        return None
                apply_build_lifecycle(row, build)
                if environment is not None:
                    assert environment_row is not None
                    apply_environment_instance_state(environment, environment_row)
                return BuildClaim(build, build.claim_token)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def transition_candidate(self, claim: BuildClaim) -> BuildTransitionCandidate | None:
        try:
            async with self._sessions() as session, session.begin():
                row = await self._locked_claim(session, claim)
                if row is None:
                    return None
                now = await self._database_now(session)
                environment_row = await self._environment_row(session, row, lock=True)
                environment = (
                    None
                    if environment_row is None
                    else await self._environment(session, environment_row)
                )
                return BuildTransitionCandidate(build_from_row(row), now, environment)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def persist_transition(
        self,
        *,
        claim: BuildClaim,
        expected: BuildTransitionCandidate,
        build: Build,
        retry_at: datetime | None,
        environment: EnvironmentInstance | None = None,
        build_log: str | None = None,
        preview_deployment_handoff: bool = False,
    ) -> bool:
        try:
            async with self._sessions() as session, session.begin():
                row = await self._locked_claim(session, claim)
                if row is None:
                    return False
                if build_from_row(row) != expected.build:
                    return False
                environment_row = None
                if environment is not None:
                    if expected.environment is None or environment.build_id != build.id:
                        return False
                    environment_row = await session.scalar(
                        select(EnvironmentInstanceRow)
                        .where(
                            EnvironmentInstanceRow.project_id == environment.project_id,
                            EnvironmentInstanceRow.id == environment.id,
                        )
                        .with_for_update()
                    )
                    if environment_row is None:
                        return False
                    current_environment = await self._environment(session, environment_row)
                    if (
                        current_environment != expected.environment
                        or environment.version != current_environment.version + 1
                    ):
                        return False
                if preview_deployment_handoff and (
                    environment is None or environment.build_id != build.id
                ):
                    return False
                apply_build_lifecycle(row, build)
                if build_log is not None:
                    if len(build_log.encode("utf-8")) > 65_536:
                        raise ValueError("Build execution log exceeds the persistence limit.")
                    await session.execute(
                        insert(BuildExecutionLogRow)
                        .values(
                            build_id=build.id,
                            generation=claim.build.generation,
                            content=build_log,
                        )
                        .on_conflict_do_update(
                            index_elements=[BuildExecutionLogRow.build_id],
                            set_={"generation": claim.build.generation, "content": build_log},
                        )
                    )
                if environment is not None:
                    assert environment_row is not None
                    apply_environment_instance_state(environment, environment_row)
                if preview_deployment_handoff:
                    assert environment is not None
                    await enqueue_hub_message(
                        session,
                        PreviewDeploymentRequested(
                            environment.project_id, environment.id, build.id
                        ),
                        available_at=expected.observed_at,
                    )
                if retry_at is not None:
                    await enqueue_hub_message(
                        session,
                        BuildExecutionRequested(
                            build.id, build.generation, build.execution_strategy
                        ),
                        available_at=retry_at,
                    )
                return True
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def recoverable_builds(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        try:
            async with self._sessions() as session:
                now = await self._database_now(session)
                rows = await session.execute(
                    select(BuildRow.id, BuildRow.generation)
                    .where(
                        BuildRow.execution_strategy == BuildExecutionStrategy.HUB_MANAGED.value,
                        or_(
                            BuildRow.status == BuildStatus.QUEUED.value,
                            and_(
                                BuildRow.status == BuildStatus.RUNNING.value,
                                BuildRow.claim_expires_at <= now,
                            ),
                        ),
                    )
                    .order_by(BuildRow.created_at, BuildRow.id)
                    .limit(batch_size)
                )
                return tuple((build_id, int(generation)) for build_id, generation in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def external_candidate(
        self, *, build_id: UUID, generation: int
    ) -> BuildTransitionCandidate | None:
        try:
            async with self._sessions() as session, session.begin():
                row = await session.scalar(
                    select(BuildRow)
                    .where(
                        BuildRow.id == build_id,
                        BuildRow.generation == generation,
                        BuildRow.execution_strategy
                        == BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                        BuildRow.status.in_((BuildStatus.QUEUED.value, BuildStatus.RUNNING.value)),
                    )
                    .with_for_update(skip_locked=True)
                )
                if row is None:
                    return None
                now = await self._database_now(session)
                return BuildTransitionCandidate(build_from_row(row), now)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def persist_external_transition(
        self,
        *,
        expected: BuildTransitionCandidate,
        build: Build,
        next_observation_at: datetime | None,
    ) -> bool:
        try:
            async with self._sessions() as session, session.begin():
                row = await session.scalar(
                    select(BuildRow)
                    .where(
                        BuildRow.id == expected.build.id,
                        BuildRow.project_id == expected.build.project_id,
                        BuildRow.repository_id == expected.build.repository_id,
                        BuildRow.generation == expected.build.generation,
                        BuildRow.execution_strategy
                        == BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                    )
                    .with_for_update()
                )
                if row is None or build_from_row(row) != expected.build:
                    return False
                if build.version != expected.build.version + 1:
                    return False
                if build.status in {BuildStatus.QUEUED, BuildStatus.RUNNING}:
                    if (
                        next_observation_at is None
                        or next_observation_at.tzinfo is None
                        or next_observation_at.utcoffset() is None
                        or next_observation_at <= expected.observed_at
                    ):
                        return False
                elif next_observation_at is not None:
                    return False
                apply_build_lifecycle(row, build)
                await session.flush()
                if next_observation_at is not None:
                    await enqueue_hub_message(
                        session,
                        BuildExecutionRequested(
                            build.id,
                            build.generation,
                            BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS,
                            build.version,
                        ),
                        available_at=next_observation_at,
                    )
                return True
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def recoverable_external_builds(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        try:
            async with self._sessions() as session:
                rows = await session.execute(
                    select(BuildRow.id, BuildRow.generation)
                    .where(
                        BuildRow.execution_strategy
                        == BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                        BuildRow.status.in_((BuildStatus.QUEUED.value, BuildStatus.RUNNING.value)),
                    )
                    .order_by(BuildRow.created_at, BuildRow.id)
                    .limit(batch_size)
                )
                return tuple((build_id, int(generation)) for build_id, generation in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def external_cancellation_candidate(
        self, *, build_id: UUID, generation: int
    ) -> BuildTransitionCandidate | None:
        try:
            async with self._sessions() as session, session.begin():
                row = await session.scalar(
                    select(BuildRow)
                    .where(
                        BuildRow.id == build_id,
                        BuildRow.generation == generation,
                        BuildRow.execution_strategy
                        == BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                        BuildRow.status == BuildStatus.CANCELLED.value,
                        BuildRow.started_at.is_not(None),
                        BuildRow.external_cancel_confirmed_at.is_(None),
                    )
                    .with_for_update(skip_locked=True)
                )
                if row is None:
                    return None
                return BuildTransitionCandidate(
                    build_from_row(row), await self._database_now(session)
                )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def persist_external_cancellation(
        self, *, expected: BuildTransitionCandidate, build: Build
    ) -> bool:
        try:
            async with self._sessions() as session, session.begin():
                row = await session.scalar(
                    select(BuildRow)
                    .where(
                        BuildRow.id == expected.build.id,
                        BuildRow.project_id == expected.build.project_id,
                        BuildRow.repository_id == expected.build.repository_id,
                        BuildRow.generation == expected.build.generation,
                        BuildRow.execution_strategy
                        == BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                        BuildRow.status == BuildStatus.CANCELLED.value,
                    )
                    .with_for_update()
                )
                if row is None or build_from_row(row) != expected.build:
                    return False
                if (
                    build.status is not BuildStatus.CANCELLED
                    or build.external_cancel_confirmed_at is None
                    or build.version != expected.build.version + 1
                ):
                    return False
                apply_build_lifecycle(row, build)
                await session.flush()
                return True
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def recoverable_external_cancellations(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        try:
            async with self._sessions() as session:
                rows = await session.execute(
                    select(BuildRow.id, BuildRow.generation)
                    .where(
                        BuildRow.execution_strategy
                        == BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                        BuildRow.status == BuildStatus.CANCELLED.value,
                        BuildRow.started_at.is_not(None),
                        BuildRow.external_cancel_confirmed_at.is_(None),
                    )
                    .order_by(BuildRow.completed_at, BuildRow.id)
                    .limit(batch_size)
                )
                return tuple((build_id, int(generation)) for build_id, generation in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def _locked_claim(self, session: AsyncSession, claim: BuildClaim) -> BuildRow | None:
        row = await session.scalar(
            select(BuildRow)
            .where(
                BuildRow.id == claim.build.id,
                BuildRow.project_id == claim.build.project_id,
                BuildRow.generation == claim.build.generation,
                BuildRow.status == BuildStatus.RUNNING.value,
                BuildRow.claim_token == claim.claim_token,
            )
            .with_for_update()
        )
        if row is None:
            return None
        now = await self._database_now(session)
        if row.claim_expires_at is None or row.claim_expires_at <= now:
            return None
        return row

    async def _environment_row(
        self, session: AsyncSession, build: BuildRow, *, lock: bool
    ) -> EnvironmentInstanceRow | None:
        statement: Select[tuple[EnvironmentInstanceRow]] = select(EnvironmentInstanceRow).where(
            EnvironmentInstanceRow.project_id == build.project_id,
            EnvironmentInstanceRow.build_id == build.id,
        )
        if lock:
            statement = statement.with_for_update()
        return cast(EnvironmentInstanceRow | None, await session.scalar(statement))

    async def _environment(
        self, session: AsyncSession, row: EnvironmentInstanceRow
    ) -> EnvironmentInstance:
        resources = tuple(
            await session.scalars(
                select(EnvironmentInstanceResourceRow).where(
                    EnvironmentInstanceResourceRow.project_id == row.project_id,
                    EnvironmentInstanceResourceRow.environment_id == row.id,
                )
            )
        )
        deployments = tuple(
            await session.scalars(
                select(EnvironmentInstanceDeploymentRow).where(
                    EnvironmentInstanceDeploymentRow.project_id == row.project_id,
                    EnvironmentInstanceDeploymentRow.environment_id == row.id,
                )
            )
        )
        return environment_instance_from_rows(row, resources, deployments)

    @staticmethod
    async def _database_now(session: AsyncSession) -> datetime:
        value = await session.scalar(select(func.now()))
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise RuntimeError("Database clock returned an invalid timestamp")
        return value.astimezone(UTC)
