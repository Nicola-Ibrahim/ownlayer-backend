"""Short-transaction build claims, completion, and recovery persistence."""

from datetime import datetime
from typing import cast
from uuid import UUID

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.delivery.image_build import (
    ImageBuild,
    ImageBuildExecutionStrategy,
    ImageBuildStatus,
)
from hub.domain.environments.instance import EnvironmentInstance
from hub.infra.persistence.delivery.image_build_models import (
    ImageBuildExecutionLogRow,
    ImageBuildRow,
)
from hub.infra.persistence.delivery.mapping import apply_image_build_lifecycle, image_build_from_row
from hub.infra.persistence.environments.mapping import (
    apply_environment_instance_state,
    reconstruct_environment_instance,
)
from hub.infra.persistence.environments.models import EnvironmentInstanceRow
from ownlayer_contracts.delivery import (
    image_build,
    preview_deploy,
    workflow_image_build,
)
from shared.db.database_time import database_now
from shared.outbox.repository import enqueue_outbox_message
from worker.jobs.builds.contracts import (
    ImageBuildClaim,
    ImageBuildClaimCandidate,
    ImageBuildExecutionRepository,
    ImageBuildTransitionCandidate,
)


class SQLAlchemyImageBuildExecutionRepository(ImageBuildExecutionRepository):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
    ) -> None:
        self._sessions = sessions

    async def claim_candidate(
        self, *, build_id: UUID, generation: int
    ) -> ImageBuildClaimCandidate | None:
        async with self._sessions() as session, session.begin():
            now = await database_now(session)
            row = await session.scalar(
                select(ImageBuildRow)
                .where(
                    ImageBuildRow.id == build_id,
                    ImageBuildRow.generation == generation,
                    ImageBuildRow.execution_strategy
                    == ImageBuildExecutionStrategy.HUB_MANAGED.value,
                    or_(
                        ImageBuildRow.status == ImageBuildStatus.QUEUED.value,
                        and_(
                            ImageBuildRow.status == ImageBuildStatus.RUNNING.value,
                            ImageBuildRow.claim_expires_at <= now,
                        ),
                    ),
                )
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            now = await database_now(session)
            build = image_build_from_row(row)
            if build.status is ImageBuildStatus.RUNNING and (
                build.claim_expires_at is None or build.claim_expires_at > now
            ):
                return None
            environment_row = await self._environment_row(session, row, lock=True)
            environment = (
                None
                if environment_row is None
                else await reconstruct_environment_instance(session, environment_row)
            )
            return ImageBuildClaimCandidate(build, now, environment)

    async def persist_claim(
        self,
        *,
        expected: ImageBuildClaimCandidate,
        build: ImageBuild,
        environment: EnvironmentInstance | None = None,
    ) -> ImageBuildClaim | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ImageBuildRow)
                .where(
                    ImageBuildRow.id == expected.build.id,
                    ImageBuildRow.project_id == expected.build.project_id,
                    ImageBuildRow.generation == expected.build.generation,
                )
                .with_for_update()
            )
            if row is None or image_build_from_row(row) != expected.build:
                return None
            now = await database_now(session)
            if build.status is not ImageBuildStatus.RUNNING or build.claim_expires_at is None:
                return None
            if expected.build.status is ImageBuildStatus.QUEUED:
                if (
                    build.version != expected.build.version + 1
                    or build.attempts != expected.build.attempts + 1
                    or build.started_at is None
                    or build.provider_reference is None
                ):
                    return None
            elif (
                expected.build.status is not ImageBuildStatus.RUNNING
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
                current_environment = await reconstruct_environment_instance(
                    session, environment_row
                )
                if (
                    current_environment != expected.environment
                    or environment.version != current_environment.version + 1
                ):
                    return None
            apply_image_build_lifecycle(row, build)
            if environment is not None:
                assert environment_row is not None
                apply_environment_instance_state(environment, environment_row)
            return ImageBuildClaim(build, build.claim_token)

    async def transition_candidate(
        self, claim: ImageBuildClaim
    ) -> ImageBuildTransitionCandidate | None:
        async with self._sessions() as session, session.begin():
            row = await self._locked_claim(session, claim)
            if row is None:
                return None
            now = await database_now(session)
            environment_row = await self._environment_row(session, row, lock=True)
            environment = (
                None
                if environment_row is None
                else await reconstruct_environment_instance(session, environment_row)
            )
            return ImageBuildTransitionCandidate(image_build_from_row(row), now, environment)

    async def persist_transition(
        self,
        *,
        claim: ImageBuildClaim,
        expected: ImageBuildTransitionCandidate,
        build: ImageBuild,
        retry_at: datetime | None,
        environment: EnvironmentInstance | None = None,
        build_log: str | None = None,
        preview_deployment_handoff: bool = False,
    ) -> bool:
        async with self._sessions() as session, session.begin():
            row = await self._locked_claim(session, claim)
            if row is None:
                return False
            if image_build_from_row(row) != expected.build:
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
                current_environment = await reconstruct_environment_instance(
                    session, environment_row
                )
                if (
                    current_environment != expected.environment
                    or environment.version != current_environment.version + 1
                ):
                    return False
            if preview_deployment_handoff and (
                environment is None or environment.build_id != build.id
            ):
                return False
            apply_image_build_lifecycle(row, build)
            if build_log is not None:
                if len(build_log.encode("utf-8")) > 65_536:
                    raise ValueError("Build execution log exceeds the persistence limit.")
                await session.execute(
                    insert(ImageBuildExecutionLogRow)
                    .values(
                        build_id=build.id,
                        generation=claim.build.generation,
                        content=build_log,
                    )
                    .on_conflict_do_update(
                        index_elements=[ImageBuildExecutionLogRow.build_id],
                        set_={"generation": claim.build.generation, "content": build_log},
                    )
                )
            if environment is not None:
                assert environment_row is not None
                apply_environment_instance_state(environment, environment_row)
            if preview_deployment_handoff:
                assert environment is not None
                _preview_message = preview_deploy(environment.project_id, environment.id, build.id)
                await enqueue_outbox_message(
                    session,
                    _preview_message.topic,
                    _preview_message.payload,
                    message_id=_preview_message.message_id,
                    available_at=expected.observed_at,
                )
            if retry_at is not None:
                _build_message = (
                    workflow_image_build(build.id, build.generation, version=None)
                    if build.execution_strategy
                    is ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                    else image_build(build.id, build.generation)
                )
                await enqueue_outbox_message(
                    session,
                    _build_message.topic,
                    _build_message.payload,
                    message_id=_build_message.message_id,
                    available_at=retry_at,
                )
            return True

    async def recoverable_builds(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        async with self._sessions() as session:
            now = await database_now(session)
            rows = await session.execute(
                select(ImageBuildRow.id, ImageBuildRow.generation)
                .where(
                    ImageBuildRow.execution_strategy
                    == ImageBuildExecutionStrategy.HUB_MANAGED.value,
                    or_(
                        ImageBuildRow.status == ImageBuildStatus.QUEUED.value,
                        and_(
                            ImageBuildRow.status == ImageBuildStatus.RUNNING.value,
                            ImageBuildRow.claim_expires_at <= now,
                        ),
                    ),
                )
                .order_by(ImageBuildRow.created_at, ImageBuildRow.id)
                .limit(batch_size)
            )
            return tuple((build_id, int(generation)) for build_id, generation in rows)

    async def external_candidate(
        self, *, build_id: UUID, generation: int
    ) -> ImageBuildTransitionCandidate | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ImageBuildRow)
                .where(
                    ImageBuildRow.id == build_id,
                    ImageBuildRow.generation == generation,
                    ImageBuildRow.execution_strategy
                    == ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                    ImageBuildRow.status.in_(
                        (ImageBuildStatus.QUEUED.value, ImageBuildStatus.RUNNING.value)
                    ),
                )
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            now = await database_now(session)
            return ImageBuildTransitionCandidate(image_build_from_row(row), now)

    async def persist_external_transition(
        self,
        *,
        expected: ImageBuildTransitionCandidate,
        build: ImageBuild,
        next_observation_at: datetime | None,
    ) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ImageBuildRow)
                .where(
                    ImageBuildRow.id == expected.build.id,
                    ImageBuildRow.project_id == expected.build.project_id,
                    ImageBuildRow.repository_id == expected.build.repository_id,
                    ImageBuildRow.generation == expected.build.generation,
                    ImageBuildRow.execution_strategy
                    == ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                )
                .with_for_update()
            )
            if row is None or image_build_from_row(row) != expected.build:
                return False
            if build.version != expected.build.version + 1:
                return False
            if build.status in {ImageBuildStatus.QUEUED, ImageBuildStatus.RUNNING}:
                if (
                    next_observation_at is None
                    or next_observation_at.tzinfo is None
                    or next_observation_at.utcoffset() is None
                    or next_observation_at <= expected.observed_at
                ):
                    return False
            elif next_observation_at is not None:
                return False
            apply_image_build_lifecycle(row, build)
            await session.flush()
            if next_observation_at is not None:
                _outbox_message = workflow_image_build(
                    build.id, build.generation, version=build.version
                )
                await enqueue_outbox_message(
                    session,
                    _outbox_message.topic,
                    _outbox_message.payload,
                    message_id=_outbox_message.message_id,
                    available_at=next_observation_at,
                )
            return True

    async def recoverable_external_builds(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        async with self._sessions() as session:
            rows = await session.execute(
                select(ImageBuildRow.id, ImageBuildRow.generation)
                .where(
                    ImageBuildRow.execution_strategy
                    == ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                    ImageBuildRow.status.in_(
                        (ImageBuildStatus.QUEUED.value, ImageBuildStatus.RUNNING.value)
                    ),
                )
                .order_by(ImageBuildRow.created_at, ImageBuildRow.id)
                .limit(batch_size)
            )
            return tuple((build_id, int(generation)) for build_id, generation in rows)

    async def external_cancellation_candidate(
        self, *, build_id: UUID, generation: int
    ) -> ImageBuildTransitionCandidate | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ImageBuildRow)
                .where(
                    ImageBuildRow.id == build_id,
                    ImageBuildRow.generation == generation,
                    ImageBuildRow.execution_strategy
                    == ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                    ImageBuildRow.status == ImageBuildStatus.CANCELLED.value,
                    ImageBuildRow.started_at.is_not(None),
                    ImageBuildRow.external_cancel_confirmed_at.is_(None),
                )
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            return ImageBuildTransitionCandidate(
                image_build_from_row(row), await database_now(session)
            )

    async def persist_external_cancellation(
        self, *, expected: ImageBuildTransitionCandidate, build: ImageBuild
    ) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ImageBuildRow)
                .where(
                    ImageBuildRow.id == expected.build.id,
                    ImageBuildRow.project_id == expected.build.project_id,
                    ImageBuildRow.repository_id == expected.build.repository_id,
                    ImageBuildRow.generation == expected.build.generation,
                    ImageBuildRow.execution_strategy
                    == ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                    ImageBuildRow.status == ImageBuildStatus.CANCELLED.value,
                )
                .with_for_update()
            )
            if row is None or image_build_from_row(row) != expected.build:
                return False
            if (
                build.status is not ImageBuildStatus.CANCELLED
                or build.external_cancel_confirmed_at is None
                or build.version != expected.build.version + 1
            ):
                return False
            apply_image_build_lifecycle(row, build)
            await session.flush()
            return True

    async def recoverable_external_cancellations(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        async with self._sessions() as session:
            rows = await session.execute(
                select(ImageBuildRow.id, ImageBuildRow.generation)
                .where(
                    ImageBuildRow.execution_strategy
                    == ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                    ImageBuildRow.status == ImageBuildStatus.CANCELLED.value,
                    ImageBuildRow.started_at.is_not(None),
                    ImageBuildRow.external_cancel_confirmed_at.is_(None),
                )
                .order_by(ImageBuildRow.completed_at, ImageBuildRow.id)
                .limit(batch_size)
            )
            return tuple((build_id, int(generation)) for build_id, generation in rows)

    async def _locked_claim(
        self, session: AsyncSession, claim: ImageBuildClaim
    ) -> ImageBuildRow | None:
        row = await session.scalar(
            select(ImageBuildRow)
            .where(
                ImageBuildRow.id == claim.build.id,
                ImageBuildRow.project_id == claim.build.project_id,
                ImageBuildRow.generation == claim.build.generation,
                ImageBuildRow.status == ImageBuildStatus.RUNNING.value,
                ImageBuildRow.claim_token == claim.claim_token,
            )
            .with_for_update()
        )
        if row is None:
            return None
        now = await database_now(session)
        if row.claim_expires_at is None or row.claim_expires_at <= now:
            return None
        return row

    async def _environment_row(
        self, session: AsyncSession, build: ImageBuildRow, *, lock: bool
    ) -> EnvironmentInstanceRow | None:
        statement: Select[tuple[EnvironmentInstanceRow]] = select(EnvironmentInstanceRow).where(
            EnvironmentInstanceRow.project_id == build.project_id,
            EnvironmentInstanceRow.build_id == build.id,
        )
        if lock:
            statement = statement.with_for_update()
        return cast(EnvironmentInstanceRow | None, await session.scalar(statement))
