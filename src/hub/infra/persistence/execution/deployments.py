"""Short-transaction worker claims and recovery for Hub-managed deployments."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.interfaces.delivery import (
    DeploymentClaim,
    DeploymentClaimCandidate,
    DeploymentExecutionQueue,
    DeploymentTransitionCandidate,
)
from hub.application.messages.delivery import DeploymentExecutionRequested
from hub.application.shared.errors import ledger_unavailable
from hub.domain.delivery.deployment import (
    Deployment,
    DeploymentExecutionStrategy,
    DeploymentStatus,
)
from hub.domain.environments.instance import EnvironmentInstance
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.services.active_release import ActiveServiceRelease
from hub.infra.persistence.deployment_mapping import (
    deployment_from_row,
    deployment_row_from_state,
)
from hub.infra.persistence.environment_mapping import (
    apply_environment_instance_state,
    environment_instance_from_rows,
)
from hub.infra.persistence.models.build import BuildRow
from hub.infra.persistence.models.deployments import (
    DeploymentExecutionLogRow,
    DeploymentRow,
    EnvironmentInstanceDeploymentRow,
)
from hub.infra.persistence.models.environments import (
    EnvironmentInstanceResourceRow,
    EnvironmentInstanceRow,
)
from hub.infra.persistence.models.onboarding import ProjectOnboardingRow
from hub.infra.persistence.models.services import ActiveServiceReleaseRow
from hub.infra.persistence.onboarding_mapping import onboarding_from_row
from hub.infra.persistence.outbox import enqueue_hub_message


class SQLAlchemyDeploymentExecutionQueue(DeploymentExecutionQueue):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def claim_candidate(
        self, *, deployment_id: UUID, generation: int
    ) -> DeploymentClaimCandidate | None:
        try:
            async with self._sessions() as session, session.begin():
                now = await self._database_now(session)
                row = await session.scalar(
                    select(DeploymentRow)
                    .where(
                        DeploymentRow.id == deployment_id,
                        DeploymentRow.generation == generation,
                        DeploymentRow.execution_strategy
                        == DeploymentExecutionStrategy.HUB_MANAGED.value,
                        or_(
                            and_(
                                DeploymentRow.status == DeploymentStatus.REQUESTED.value,
                                DeploymentRow.claim_token.is_(None),
                            ),
                            and_(
                                DeploymentRow.status.in_(
                                    (
                                        DeploymentStatus.DEPLOYING.value,
                                        DeploymentStatus.VERIFYING.value,
                                        DeploymentStatus.DELETING.value,
                                    )
                                ),
                                or_(
                                    DeploymentRow.claim_token.is_(None),
                                    DeploymentRow.claim_expires_at <= now,
                                ),
                            ),
                        ),
                    )
                    .with_for_update(skip_locked=True)
                )
                if row is None:
                    return None
                now = await self._database_now(session)
                deployment = deployment_from_row(row)
                if deployment.claim_expires_at is not None and deployment.claim_expires_at > now:
                    return None
                return DeploymentClaimCandidate(deployment, now)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def persist_claim(
        self, *, expected: DeploymentClaimCandidate, deployment: Deployment
    ) -> DeploymentClaim | None:
        try:
            async with self._sessions() as session, session.begin():
                row = await session.scalar(
                    select(DeploymentRow)
                    .where(
                        DeploymentRow.id == expected.deployment.id,
                        DeploymentRow.project_id == expected.deployment.project_id,
                        DeploymentRow.generation == expected.deployment.generation,
                    )
                    .with_for_update()
                )
                if row is None or deployment_from_row(row) != expected.deployment:
                    return None
                now = await self._database_now(session)
                if (
                    deployment.generation != expected.deployment.generation
                    or deployment.version != expected.deployment.version + 1
                    or deployment.claim_token is None
                    or deployment.claim_expires_at is None
                    or deployment.claim_expires_at <= now
                    or (
                        expected.deployment.claim_expires_at is not None
                        and expected.deployment.claim_expires_at > now
                    )
                    or deployment.status != expected.deployment.status
                    and not (
                        expected.deployment.status is DeploymentStatus.REQUESTED
                        and deployment.status is DeploymentStatus.DEPLOYING
                    )
                ):
                    return None
                self._apply(deployment, row)
                return DeploymentClaim(deployment, deployment.claim_token)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def transition_candidate(
        self, claim: DeploymentClaim
    ) -> DeploymentTransitionCandidate | None:
        try:
            async with self._sessions() as session, session.begin():
                row = await self._locked_claim(session, claim)
                if row is None:
                    return None
                now = await self._database_now(session)
                environment_row = await session.scalar(
                    select(EnvironmentInstanceRow)
                    .where(
                        EnvironmentInstanceRow.project_id == row.project_id,
                        EnvironmentInstanceRow.id == row.environment_id,
                    )
                    .with_for_update()
                )
                if environment_row is None:
                    return None
                environment = await self._environment(session, environment_row)
                return DeploymentTransitionCandidate(deployment_from_row(row), now, environment)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def persist_transition(
        self,
        *,
        claim: DeploymentClaim,
        expected: DeploymentTransitionCandidate,
        deployment: Deployment,
        available_at: datetime | None,
        environment: EnvironmentInstance | None = None,
        log_content: str | None = None,
    ) -> bool:
        try:
            async with self._sessions() as session, session.begin():
                row = await self._locked_claim(session, claim)
                if row is None or deployment_from_row(row) != expected.deployment:
                    return False
                if environment is not None:
                    if expected.environment is None:
                        return False
                    environment_row = await session.scalar(
                        select(EnvironmentInstanceRow)
                        .where(
                            EnvironmentInstanceRow.project_id == expected.environment.project_id,
                            EnvironmentInstanceRow.id == expected.environment.id,
                        )
                        .with_for_update()
                    )
                    if environment_row is None:
                        return False
                    current_environment = await self._environment(session, environment_row)
                    if (
                        current_environment != expected.environment
                        or environment.version != current_environment.version + 1
                        or deployment.id not in environment.deployment_ids
                    ):
                        return False
                if deployment.generation == claim.deployment.generation + 1:
                    if (
                        deployment.status is not DeploymentStatus.REQUESTED
                        or deployment.claim_token is not None
                        or available_at is None
                        or deployment.version != expected.deployment.version + 2
                    ):
                        return False
                elif deployment.generation != claim.deployment.generation:
                    return False
                elif deployment.version != expected.deployment.version + 1:
                    return False
                if log_content is not None and (
                    not isinstance(log_content, str) or len(log_content.encode("utf-8")) > 65_536
                ):
                    return False
                association = None
                if environment is not None:
                    association = await session.scalar(
                        select(EnvironmentInstanceDeploymentRow)
                        .where(
                            EnvironmentInstanceDeploymentRow.project_id == environment.project_id,
                            EnvironmentInstanceDeploymentRow.environment_id == environment.id,
                            EnvironmentInstanceDeploymentRow.deployment_id == deployment.id,
                        )
                        .with_for_update()
                    )
                    if association is None:
                        return False
                self._apply(deployment, row)
                if log_content is not None:
                    log_row = await session.get(
                        DeploymentExecutionLogRow, deployment.id, with_for_update=True
                    )
                    if log_row is None:
                        session.add(
                            DeploymentExecutionLogRow(
                                deployment_id=deployment.id,
                                generation=deployment.generation,
                                content=log_content,
                            )
                        )
                    else:
                        log_row.generation = deployment.generation
                        log_row.content = log_content
                if environment is not None:
                    assert environment_row is not None
                    apply_environment_instance_state(environment, environment_row)
                    assert association is not None
                    association.ready = deployment.id in environment.ready_deployment_ids
                    association.cleanup_pending = (
                        deployment.id in environment.pending_deployment_cleanup_ids
                    )
                if available_at is not None:
                    await enqueue_hub_message(
                        session,
                        DeploymentExecutionRequested(
                            deployment.id, deployment.generation, deployment.execution_strategy
                        ),
                        available_at=available_at,
                    )
                return True
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def recoverable_deployments(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        try:
            async with self._sessions() as session:
                now = await self._database_now(session)
                rows = await session.execute(
                    select(DeploymentRow.id, DeploymentRow.generation)
                    .where(
                        DeploymentRow.execution_strategy
                        == DeploymentExecutionStrategy.HUB_MANAGED.value,
                        or_(
                            and_(
                                DeploymentRow.status == DeploymentStatus.REQUESTED.value,
                                DeploymentRow.claim_token.is_(None),
                            ),
                            and_(
                                DeploymentRow.status.in_(
                                    (
                                        DeploymentStatus.DEPLOYING.value,
                                        DeploymentStatus.VERIFYING.value,
                                        DeploymentStatus.DELETING.value,
                                    )
                                ),
                                or_(
                                    DeploymentRow.claim_token.is_(None),
                                    DeploymentRow.claim_expires_at <= now,
                                ),
                            ),
                        ),
                    )
                    .order_by(DeploymentRow.created_at, DeploymentRow.id)
                    .limit(batch_size)
                )
                return tuple((deployment_id, int(generation)) for deployment_id, generation in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def external_candidate(
        self, *, deployment_id: UUID, generation: int
    ) -> DeploymentTransitionCandidate | None:
        try:
            async with self._sessions() as session, session.begin():
                row = await session.scalar(
                    select(DeploymentRow)
                    .where(
                        DeploymentRow.id == deployment_id,
                        DeploymentRow.generation == generation,
                        DeploymentRow.execution_strategy
                        == DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                        DeploymentRow.status.in_(
                            (
                                DeploymentStatus.REQUESTED.value,
                                DeploymentStatus.DEPLOYING.value,
                                DeploymentStatus.VERIFYING.value,
                            )
                        ),
                    )
                    .with_for_update(skip_locked=True)
                )
                if row is None:
                    return None
                build_service_id = await session.scalar(
                    select(BuildRow.service_id).where(
                        BuildRow.project_id == row.project_id,
                        BuildRow.repository_id == row.repository_id,
                        BuildRow.id == row.build_id,
                    )
                )
                onboarding_row = await session.scalar(
                    select(ProjectOnboardingRow).where(
                        ProjectOnboardingRow.project_id == row.project_id
                    )
                )
                return DeploymentTransitionCandidate(
                    deployment_from_row(row),
                    await self._database_now(session),
                    service_id=build_service_id,
                    onboarding=(
                        None if onboarding_row is None else onboarding_from_row(onboarding_row)
                    ),
                    active_release=(
                        None
                        if build_service_id is None or row.project_environment_id is None
                        else await self._active_release(
                            session,
                            project_id=row.project_id,
                            service_id=build_service_id,
                            environment_id=row.project_environment_id,
                        )
                    ),
                )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def persist_external_transition(
        self,
        *,
        expected: DeploymentTransitionCandidate,
        deployment: Deployment,
        next_observation_at: datetime | None,
        active_release: ActiveServiceRelease | None = None,
        onboarding: ProjectOnboarding | None = None,
    ) -> bool:
        try:
            async with self._sessions() as session, session.begin():
                if active_release is not None:
                    current_release = await session.scalar(
                        select(ActiveServiceReleaseRow)
                        .where(
                            ActiveServiceReleaseRow.project_id == active_release.project_id,
                            ActiveServiceReleaseRow.service_id == active_release.service_id,
                            ActiveServiceReleaseRow.environment_id == active_release.environment_id,
                        )
                        .with_for_update()
                    )
                    if (
                        current_release is not None
                        and current_release.accepted_at >= active_release.accepted_at
                    ):
                        return False
                onboarding_row = None
                if onboarding is not None:
                    expected_onboarding = expected.onboarding
                    if (
                        expected_onboarding is None
                        or deployment.status is not DeploymentStatus.READY
                        or deployment.project_environment_id is None
                        or deployment.ready_at is None
                    ):
                        return False
                    try:
                        expected_update = expected_onboarding.record_production_deployment(
                            deployment_id=deployment.id,
                            environment_id=deployment.project_environment_id,
                            completed_at=deployment.ready_at,
                        )
                    except DomainError:
                        return False
                    if onboarding != expected_update:
                        return False
                    onboarding_row = await session.scalar(
                        select(ProjectOnboardingRow)
                        .where(ProjectOnboardingRow.project_id == expected_onboarding.project_id)
                        .with_for_update()
                    )
                    if (
                        onboarding_row is None
                        or onboarding_from_row(onboarding_row) != expected_onboarding
                    ):
                        return False
                row = await session.scalar(
                    select(DeploymentRow)
                    .where(
                        DeploymentRow.project_id == expected.deployment.project_id,
                        DeploymentRow.id == expected.deployment.id,
                        DeploymentRow.generation == expected.deployment.generation,
                        DeploymentRow.execution_strategy
                        == DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                    )
                    .with_for_update()
                )
                if row is None or deployment_from_row(row) != expected.deployment:
                    return False
                if deployment.version <= expected.deployment.version:
                    return False
                active = deployment.status in {
                    DeploymentStatus.DEPLOYING,
                    DeploymentStatus.VERIFYING,
                }
                if active != (next_observation_at is not None):
                    return False
                if deployment.status is DeploymentStatus.READY:
                    if active_release is not None and (
                        expected.service_id is None
                        or active_release.service_id != expected.service_id
                        or active_release.project_id != deployment.project_id
                        or active_release.environment_id != deployment.project_environment_id
                        or active_release.deployment_id != deployment.id
                        or active_release.accepted_at != deployment.created_at
                    ):
                        return False
                elif active_release is not None:
                    return False
                if next_observation_at is not None and (
                    next_observation_at.tzinfo is None
                    or next_observation_at.utcoffset() is None
                    or next_observation_at <= expected.observed_at
                ):
                    return False
                self._apply(deployment, row)
                row.external_workflow_run_id = deployment.external_workflow_run_id
                row.next_observation_at = next_observation_at
                await session.flush()
                if active_release is not None:
                    from sqlalchemy.dialects.postgresql import insert

                    statement = insert(ActiveServiceReleaseRow).values(
                        project_id=active_release.project_id,
                        service_id=active_release.service_id,
                        environment_id=active_release.environment_id,
                        deployment_id=active_release.deployment_id,
                        activated_at=active_release.activated_at,
                        accepted_at=active_release.accepted_at,
                    )
                    await session.execute(
                        statement.on_conflict_do_update(
                            index_elements=(
                                ActiveServiceReleaseRow.project_id,
                                ActiveServiceReleaseRow.service_id,
                                ActiveServiceReleaseRow.environment_id,
                            ),
                            set_={
                                "deployment_id": statement.excluded.deployment_id,
                                "activated_at": statement.excluded.activated_at,
                                "accepted_at": statement.excluded.accepted_at,
                            },
                            where=(
                                statement.excluded.accepted_at > ActiveServiceReleaseRow.accepted_at
                            ),
                        )
                    )
                if onboarding_row is not None:
                    assert onboarding is not None
                    onboarding_row.revision = onboarding.revision
                    onboarding_row.completed_at = onboarding.completed_at
                    onboarding_row.completion_deployment_id = onboarding.completion_deployment_id
                if next_observation_at is not None:
                    await enqueue_hub_message(
                        session,
                        DeploymentExecutionRequested(
                            deployment.id,
                            deployment.generation,
                            DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS,
                            deployment.version,
                        ),
                        available_at=next_observation_at,
                    )
                return True
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def recoverable_external_deployments(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        try:
            async with self._sessions() as session:
                rows = await session.execute(
                    select(DeploymentRow.id, DeploymentRow.generation)
                    .where(
                        DeploymentRow.execution_strategy
                        == DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                        DeploymentRow.status.in_(
                            (
                                DeploymentStatus.REQUESTED.value,
                                DeploymentStatus.DEPLOYING.value,
                                DeploymentStatus.VERIFYING.value,
                            )
                        ),
                    )
                    .order_by(DeploymentRow.created_at, DeploymentRow.id)
                    .limit(batch_size)
                )
                return tuple((deployment_id, int(generation)) for deployment_id, generation in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def _locked_claim(
        self, session: AsyncSession, claim: DeploymentClaim
    ) -> DeploymentRow | None:
        row = await session.scalar(
            select(DeploymentRow)
            .where(
                DeploymentRow.id == claim.deployment.id,
                DeploymentRow.project_id == claim.deployment.project_id,
                DeploymentRow.generation == claim.deployment.generation,
                DeploymentRow.claim_token == claim.claim_token,
            )
            .with_for_update()
        )
        if row is None:
            return None
        now = await self._database_now(session)
        if row.claim_expires_at is None or row.claim_expires_at <= now:
            return None
        return row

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
    async def _active_release(
        session: AsyncSession,
        *,
        project_id: UUID,
        service_id: UUID,
        environment_id: UUID,
    ) -> ActiveServiceRelease | None:
        row = await session.get(ActiveServiceReleaseRow, (project_id, service_id, environment_id))
        if row is None:
            return None
        return ActiveServiceRelease(
            project_id=row.project_id,
            service_id=row.service_id,
            environment_id=row.environment_id,
            deployment_id=row.deployment_id,
            activated_at=row.activated_at,
            accepted_at=row.accepted_at,
        )

    @staticmethod
    def _apply(deployment: Deployment, row: DeploymentRow) -> None:
        updated = deployment_row_from_state(deployment)
        for field in (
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
            "external_workflow_run_id",
            "next_observation_at",
            "claim_token",
            "claim_expires_at",
            "endpoint_url",
            "routing_reference",
            "failure_code",
        ):
            setattr(row, field, getattr(updated, field))

    @staticmethod
    async def _database_now(session: AsyncSession) -> datetime:
        value = await session.scalar(select(func.now()))
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise RuntimeError("Database clock returned an invalid timestamp")
        return value.astimezone(UTC)
