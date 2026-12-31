"""Short-transaction worker claims and recovery for Hub-managed deployments."""

from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import BigInteger, and_, cast, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentCapacity,
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from hub.domain.delivery.image_build import ImageBuildStatus
from hub.domain.delivery.target import ApplicationDeploymentTarget
from hub.domain.environments.instance import EnvironmentDependency, EnvironmentInstance
from hub.domain.errors import DomainError, TransitionViolation
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.services.active_release import ActiveServiceRelease
from hub.infra.persistence.delivery.application_deployment_models import (
    ApplicationDeploymentExecutionLogRow,
    ApplicationDeploymentRow,
)
from hub.infra.persistence.delivery.image_build_models import ImageBuildRow
from hub.infra.persistence.delivery.mapping import (
    application_deployment_from_row,
    application_deployment_row_from_state,
    image_build_from_row,
)
from hub.infra.persistence.environments.mapping import (
    apply_environment_instance_state,
    reconstruct_environment_instance,
)
from hub.infra.persistence.environments.models import (
    EnvironmentInstanceDeploymentRow,
    EnvironmentInstanceRow,
)
from hub.infra.persistence.onboarding.mapping import onboarding_from_row
from hub.infra.persistence.onboarding.models import ProjectOnboardingRow
from hub.infra.persistence.services.models import ActiveServiceReleaseRow
from ownlayer_contracts import (
    ExecutionMessage,
)
from ownlayer_contracts.delivery import (
    application_deploy,
    preview_deploy,
    workflow_application_deploy,
)
from shared.db.database_time import database_now
from shared.outbox.repository import enqueue_outbox_message
from worker.errors import WorkerFailure
from worker.jobs.deployments.contracts import (
    ApplicationDeploymentClaim,
    ApplicationDeploymentClaimCandidate,
    ApplicationDeploymentExecutionRepository,
    ApplicationDeploymentTransitionCandidate,
    PreviewApplicationDeploymentExecution,
    PreviewApplicationDeploymentScheduled,
)


class SQLAlchemyApplicationDeploymentExecutionRepository(
    ApplicationDeploymentExecutionRepository, PreviewApplicationDeploymentExecution
):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def schedule(
        self,
        *,
        project_id: UUID,
        environment_id: UUID,
        build_id: UUID,
        target: ApplicationDeploymentTarget,
    ) -> PreviewApplicationDeploymentScheduled | None:
        async with self._sessions() as session, session.begin():
            environment_row = await session.scalar(
                select(EnvironmentInstanceRow)
                .where(
                    EnvironmentInstanceRow.project_id == project_id,
                    EnvironmentInstanceRow.id == environment_id,
                )
                .with_for_update()
            )
            if environment_row is None:
                return None
            environment = await reconstruct_environment_instance(session, environment_row)
            if (
                environment.build_id != build_id
                or environment.source_repository_id is None
                or environment.deployment_specification is None
            ):
                return None
            build_row = await session.scalar(
                select(ImageBuildRow).where(
                    ImageBuildRow.project_id == project_id,
                    ImageBuildRow.repository_id == environment.source_repository_id,
                    ImageBuildRow.id == build_id,
                )
            )
            if build_row is None:
                return None
            build = image_build_from_row(build_row)
            if (
                build.project_id != environment.project_id
                or build.repository_id != environment.source_repository_id
                or build.source_revision != environment.source_revision
            ):
                now = await database_now(session, clock="wall")
                try:
                    failed = environment.fail(
                        generation=environment.generation,
                        failure_code="preview_build_mismatch",
                        now=now,
                    )
                except TransitionViolation:
                    return None
                apply_environment_instance_state(failed, environment_row)
                return None
            if build.status is not ImageBuildStatus.SUCCEEDED:
                return None

            deployment_id = uuid5(
                NAMESPACE_URL,
                f"developers-hub:preview-deployment:{environment.id}:{build.id}",
            )
            existing_row = await session.scalar(
                select(ApplicationDeploymentRow).where(
                    ApplicationDeploymentRow.project_id == project_id,
                    ApplicationDeploymentRow.id == deployment_id,
                )
            )
            if existing_row is not None:
                existing = application_deployment_from_row(existing_row)
                if (
                    existing.environment_id != environment.id
                    or existing.build_id != build.id
                    or existing.specification != environment.deployment_specification
                ):
                    return None
                return PreviewApplicationDeploymentScheduled(
                    deployment_id=existing.id,
                    environment_id=environment.id,
                    status=existing.status,
                    generation=existing.generation,
                )
            if not environment.preview_deployment_is_ready:
                return None
            if environment.deployment_specification.target_id != target.id:
                raise WorkerFailure(
                    "deployment_target_unavailable",
                    "The accepted preview deployment target is not configured",
                    kind="unavailable",
                )
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:target_key))"),
                {"target_key": f"devhub-deployment-capacity:{target.id}"},
            )
            active_count, active_cpu, active_memory = (
                await session.execute(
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
                        ApplicationDeploymentRow.target_id == target.id,
                        ApplicationDeploymentRow.status.not_in(
                            (
                                ApplicationDeploymentStatus.CANCELLED.value,
                                ApplicationDeploymentStatus.DELETED.value,
                            )
                        ),
                    )
                )
            ).one()
            ApplicationDeploymentCapacity(
                int(active_count), int(active_cpu), int(active_memory), target.capacity
            ).require_available(environment.deployment_specification.resources)
            now = await database_now(session, clock="wall")
            if now >= environment.expires_at:
                return None
            deployment = ApplicationDeployment.request(
                deployment_id=deployment_id,
                environment_id=environment.id,
                environment_project_id=environment.project_id,
                build=build,
                target=target,
                specification=environment.deployment_specification,
                now=now,
            )
            updated_environment = environment.include_deployment(
                EnvironmentDependency(deployment.id, environment.project_id, environment.id),
                now=now,
            )
            session.add(application_deployment_row_from_state(deployment))
            apply_environment_instance_state(updated_environment, environment_row)
            session.add(
                EnvironmentInstanceDeploymentRow(
                    project_id=environment.project_id,
                    environment_id=environment.id,
                    deployment_id=deployment.id,
                    ready=False,
                    cleanup_pending=False,
                )
            )
            message = (
                workflow_application_deploy(deployment.id, deployment.generation, version=None)
                if deployment.execution_strategy
                is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                else application_deploy(deployment.id, deployment.generation)
            )
            await enqueue_outbox_message(
                session,
                message.topic,
                message.payload,
                message_id=message.message_id,
                available_at=now,
            )
            return PreviewApplicationDeploymentScheduled(
                deployment_id=deployment.id,
                environment_id=environment.id,
                status=deployment.status,
                generation=deployment.generation,
            )

    async def recoverable(self, *, now: datetime, limit: int) -> tuple[ExecutionMessage, ...]:
        messages: list[ExecutionMessage] = []
        after: UUID | None = None
        async with self._sessions() as session:
            while True:
                statement = select(EnvironmentInstanceRow).where(
                    EnvironmentInstanceRow.pull_request_number.is_not(None),
                    EnvironmentInstanceRow.status.in_(
                        ("requested", "building", "preparing", "ready", "failed")
                    ),
                )
                if after is not None:
                    statement = statement.where(EnvironmentInstanceRow.id > after)
                rows = tuple(
                    await session.scalars(
                        statement.order_by(EnvironmentInstanceRow.id).limit(max(1, min(limit, 500)))
                    )
                )
                if not rows:
                    break
                after = rows[-1].id
                for row in rows:
                    instance = await reconstruct_environment_instance(session, row)
                    if (
                        instance.preview_deployment_is_ready
                        and instance.build_id is not None
                        and instance.expires_at > now
                    ):
                        messages.append(
                            preview_deploy(instance.project_id, instance.id, instance.build_id)
                        )
        return tuple(messages)

    async def claim_candidate(
        self, *, deployment_id: UUID, generation: int
    ) -> ApplicationDeploymentClaimCandidate | None:
        async with self._sessions() as session, session.begin():
            now = await database_now(session)
            row = await session.scalar(
                select(ApplicationDeploymentRow)
                .where(
                    ApplicationDeploymentRow.id == deployment_id,
                    ApplicationDeploymentRow.generation == generation,
                    ApplicationDeploymentRow.execution_strategy
                    == ApplicationDeploymentExecutionStrategy.HUB_MANAGED.value,
                    or_(
                        and_(
                            ApplicationDeploymentRow.status
                            == ApplicationDeploymentStatus.REQUESTED.value,
                            ApplicationDeploymentRow.claim_token.is_(None),
                        ),
                        and_(
                            ApplicationDeploymentRow.status.in_(
                                (
                                    ApplicationDeploymentStatus.DEPLOYING.value,
                                    ApplicationDeploymentStatus.VERIFYING.value,
                                    ApplicationDeploymentStatus.DELETING.value,
                                )
                            ),
                            or_(
                                ApplicationDeploymentRow.claim_token.is_(None),
                                ApplicationDeploymentRow.claim_expires_at <= now,
                            ),
                        ),
                    ),
                )
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            now = await database_now(session)
            deployment = application_deployment_from_row(row)
            if deployment.claim_expires_at is not None and deployment.claim_expires_at > now:
                return None
            return ApplicationDeploymentClaimCandidate(deployment, now)

    async def persist_claim(
        self, *, expected: ApplicationDeploymentClaimCandidate, deployment: ApplicationDeployment
    ) -> ApplicationDeploymentClaim | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ApplicationDeploymentRow)
                .where(
                    ApplicationDeploymentRow.id == expected.deployment.id,
                    ApplicationDeploymentRow.project_id == expected.deployment.project_id,
                    ApplicationDeploymentRow.generation == expected.deployment.generation,
                )
                .with_for_update()
            )
            if row is None or application_deployment_from_row(row) != expected.deployment:
                return None
            now = await database_now(session)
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
                    expected.deployment.status is ApplicationDeploymentStatus.REQUESTED
                    and deployment.status is ApplicationDeploymentStatus.DEPLOYING
                )
            ):
                return None
            self._apply(deployment, row)
            return ApplicationDeploymentClaim(deployment, deployment.claim_token)

    async def transition_candidate(
        self, claim: ApplicationDeploymentClaim
    ) -> ApplicationDeploymentTransitionCandidate | None:
        async with self._sessions() as session, session.begin():
            row = await self._locked_claim(session, claim)
            if row is None:
                return None
            now = await database_now(session)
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
            environment = await reconstruct_environment_instance(session, environment_row)
            return ApplicationDeploymentTransitionCandidate(
                application_deployment_from_row(row), now, environment
            )

    async def persist_transition(
        self,
        *,
        claim: ApplicationDeploymentClaim,
        expected: ApplicationDeploymentTransitionCandidate,
        deployment: ApplicationDeployment,
        available_at: datetime | None,
        environment: EnvironmentInstance | None = None,
        log_content: str | None = None,
    ) -> bool:
        async with self._sessions() as session, session.begin():
            row = await self._locked_claim(session, claim)
            if row is None or application_deployment_from_row(row) != expected.deployment:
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
                current_environment = await reconstruct_environment_instance(
                    session, environment_row
                )
                if (
                    current_environment != expected.environment
                    or environment.version != current_environment.version + 1
                    or deployment.id not in environment.deployment_ids
                ):
                    return False
            if deployment.generation == claim.deployment.generation + 1:
                if (
                    deployment.status is not ApplicationDeploymentStatus.REQUESTED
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
                    ApplicationDeploymentExecutionLogRow, deployment.id, with_for_update=True
                )
                if log_row is None:
                    session.add(
                        ApplicationDeploymentExecutionLogRow(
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
                _outbox_message = (
                    workflow_application_deploy(deployment.id, deployment.generation, version=None)
                    if deployment.execution_strategy
                    is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                    else application_deploy(deployment.id, deployment.generation)
                )
                await enqueue_outbox_message(
                    session,
                    _outbox_message.topic,
                    _outbox_message.payload,
                    message_id=_outbox_message.message_id,
                    available_at=available_at,
                )
            return True

    async def recoverable_deployments(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        async with self._sessions() as session:
            now = await database_now(session)
            rows = await session.execute(
                select(ApplicationDeploymentRow.id, ApplicationDeploymentRow.generation)
                .where(
                    ApplicationDeploymentRow.execution_strategy
                    == ApplicationDeploymentExecutionStrategy.HUB_MANAGED.value,
                    or_(
                        and_(
                            ApplicationDeploymentRow.status
                            == ApplicationDeploymentStatus.REQUESTED.value,
                            ApplicationDeploymentRow.claim_token.is_(None),
                        ),
                        and_(
                            ApplicationDeploymentRow.status.in_(
                                (
                                    ApplicationDeploymentStatus.DEPLOYING.value,
                                    ApplicationDeploymentStatus.VERIFYING.value,
                                    ApplicationDeploymentStatus.DELETING.value,
                                )
                            ),
                            or_(
                                ApplicationDeploymentRow.claim_token.is_(None),
                                ApplicationDeploymentRow.claim_expires_at <= now,
                            ),
                        ),
                    ),
                )
                .order_by(ApplicationDeploymentRow.created_at, ApplicationDeploymentRow.id)
                .limit(batch_size)
            )
            return tuple((deployment_id, int(generation)) for deployment_id, generation in rows)

    async def external_candidate(
        self, *, deployment_id: UUID, generation: int
    ) -> ApplicationDeploymentTransitionCandidate | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ApplicationDeploymentRow)
                .where(
                    ApplicationDeploymentRow.id == deployment_id,
                    ApplicationDeploymentRow.generation == generation,
                    ApplicationDeploymentRow.execution_strategy
                    == ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                    ApplicationDeploymentRow.status.in_(
                        (
                            ApplicationDeploymentStatus.REQUESTED.value,
                            ApplicationDeploymentStatus.DEPLOYING.value,
                            ApplicationDeploymentStatus.VERIFYING.value,
                        )
                    ),
                )
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            build_service_id = await session.scalar(
                select(ImageBuildRow.service_id).where(
                    ImageBuildRow.project_id == row.project_id,
                    ImageBuildRow.repository_id == row.repository_id,
                    ImageBuildRow.id == row.build_id,
                )
            )
            onboarding_row = await session.scalar(
                select(ProjectOnboardingRow).where(
                    ProjectOnboardingRow.project_id == row.project_id
                )
            )
            return ApplicationDeploymentTransitionCandidate(
                application_deployment_from_row(row),
                await database_now(session),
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

    async def persist_external_transition(
        self,
        *,
        expected: ApplicationDeploymentTransitionCandidate,
        deployment: ApplicationDeployment,
        next_observation_at: datetime | None,
        active_release: ActiveServiceRelease | None = None,
        onboarding: ProjectOnboarding | None = None,
    ) -> bool:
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
                    or deployment.status is not ApplicationDeploymentStatus.READY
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
                select(ApplicationDeploymentRow)
                .where(
                    ApplicationDeploymentRow.project_id == expected.deployment.project_id,
                    ApplicationDeploymentRow.id == expected.deployment.id,
                    ApplicationDeploymentRow.generation == expected.deployment.generation,
                    ApplicationDeploymentRow.execution_strategy
                    == ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                )
                .with_for_update()
            )
            if row is None or application_deployment_from_row(row) != expected.deployment:
                return False
            if deployment.version <= expected.deployment.version:
                return False
            active = deployment.status in {
                ApplicationDeploymentStatus.DEPLOYING,
                ApplicationDeploymentStatus.VERIFYING,
            }
            if active != (next_observation_at is not None):
                return False
            if deployment.status is ApplicationDeploymentStatus.READY:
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
                _outbox_message = workflow_application_deploy(
                    deployment.id, deployment.generation, version=deployment.version
                )
                await enqueue_outbox_message(
                    session,
                    _outbox_message.topic,
                    _outbox_message.payload,
                    message_id=_outbox_message.message_id,
                    available_at=next_observation_at,
                )
            return True

    async def recoverable_external_deployments(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        async with self._sessions() as session:
            rows = await session.execute(
                select(ApplicationDeploymentRow.id, ApplicationDeploymentRow.generation)
                .where(
                    ApplicationDeploymentRow.execution_strategy
                    == ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value,
                    ApplicationDeploymentRow.status.in_(
                        (
                            ApplicationDeploymentStatus.REQUESTED.value,
                            ApplicationDeploymentStatus.DEPLOYING.value,
                            ApplicationDeploymentStatus.VERIFYING.value,
                        )
                    ),
                )
                .order_by(ApplicationDeploymentRow.created_at, ApplicationDeploymentRow.id)
                .limit(batch_size)
            )
            return tuple((deployment_id, int(generation)) for deployment_id, generation in rows)

    async def _locked_claim(
        self, session: AsyncSession, claim: ApplicationDeploymentClaim
    ) -> ApplicationDeploymentRow | None:
        row = await session.scalar(
            select(ApplicationDeploymentRow)
            .where(
                ApplicationDeploymentRow.id == claim.deployment.id,
                ApplicationDeploymentRow.project_id == claim.deployment.project_id,
                ApplicationDeploymentRow.generation == claim.deployment.generation,
                ApplicationDeploymentRow.claim_token == claim.claim_token,
            )
            .with_for_update()
        )
        if row is None:
            return None
        now = await database_now(session)
        if row.claim_expires_at is None or row.claim_expires_at <= now:
            return None
        return row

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
    def _apply(deployment: ApplicationDeployment, row: ApplicationDeploymentRow) -> None:
        updated = application_deployment_row_from_state(deployment)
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
