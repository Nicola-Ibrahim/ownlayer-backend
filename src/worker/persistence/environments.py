"""Short transaction operations for preview and environment cleanup execution."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from hub.domain.delivery.image_build import ImageBuildStatus
from hub.domain.environments.instance import EnvironmentInstance
from hub.domain.errors import TransitionViolation
from hub.domain.resources.resource import ResourceStatus
from hub.domain.source_control.connection import SourceControlProvider
from hub.infra.persistence.delivery.application_deployment_models import ApplicationDeploymentRow
from hub.infra.persistence.delivery.image_build_models import ImageBuildRow
from hub.infra.persistence.delivery.mapping import (
    application_deployment_from_row,
    application_deployment_row_from_state,
    apply_image_build_lifecycle,
    image_build_from_row,
)
from hub.infra.persistence.environments.mapping import (
    apply_environment_instance_state,
    environment_instance_associations,
    reconstruct_environment_instance,
)
from hub.infra.persistence.environments.models import (
    EnvironmentInstanceDeploymentRow,
    EnvironmentInstanceResourceRow,
    EnvironmentInstanceRow,
)
from hub.infra.persistence.resources.mapping import (
    apply_resource_operation,
    apply_resource_state,
    operation_row_from_state,
    resource_from_row,
    resource_operation_from_row,
)
from hub.infra.persistence.resources.models import ResourceOperationRow, ResourceRow
from hub.infra.persistence.source_control.models import (
    RepositoryRow,
    SourceControlConnectionRow,
)
from ownlayer_contracts.delivery import (
    application_deploy,
    workflow_application_deploy,
)
from ownlayer_contracts.resources import (
    resource_operation,
)
from shared.db.database_time import database_now
from shared.outbox.repository import enqueue_outbox_message
from worker.errors import WorkerFailure
from worker.jobs.deployments.maintenance import (
    EnvironmentCleanupCandidate,
    PreviewCleanupCandidate,
    PreviewCleanupExecution,
)
from worker.jobs.source_control.contracts import GitHubInstallation


class SQLAlchemyPreviewCleanupExecution(PreviewCleanupExecution):
    """Load detached provider inputs and persist cleanup requests in short transactions."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def list_candidates(
        self, *, after: UUID | None, limit: int
    ) -> tuple[PreviewCleanupCandidate, ...]:
        async with self._sessions() as session:
            statement = select(EnvironmentInstanceRow).where(
                EnvironmentInstanceRow.pull_request_number.is_not(None),
                EnvironmentInstanceRow.status.in_(
                    ("requested", "building", "preparing", "ready", "failed")
                ),
            )
            if after is not None:
                statement = statement.where(EnvironmentInstanceRow.id > after)
            rows = await session.scalars(
                statement.order_by(EnvironmentInstanceRow.id).limit(max(1, min(limit, 500)))
            )
            candidates: list[PreviewCleanupCandidate] = []
            for instance_row in rows:
                repository_row = None
                connection_row = None
                if instance_row.source_repository_id is not None:
                    repository_row = await session.scalar(
                        select(RepositoryRow).where(
                            RepositoryRow.project_id == instance_row.project_id,
                            RepositoryRow.id == instance_row.source_repository_id,
                        )
                    )
                    if repository_row is not None:
                        connection_row = await session.scalar(
                            select(SourceControlConnectionRow).where(
                                SourceControlConnectionRow.project_id == instance_row.project_id,
                                SourceControlConnectionRow.id == repository_row.connector_id,
                            )
                        )
                installation = None
                slug = None
                if (
                    repository_row is not None
                    and repository_row.provider == SourceControlProvider.GITHUB.value
                    and connection_row is not None
                    and connection_row.connected
                    and connection_row.installation_id is not None
                ):
                    installation = GitHubInstallation(connection_row.installation_id)
                    slug = repository_row.slug
                candidates.append(
                    PreviewCleanupCandidate(
                        environment_id=instance_row.id,
                        project_id=instance_row.project_id,
                        pull_request_number=instance_row.pull_request_number,
                        installation=installation,
                        repository_slug=slug,
                    )
                )
            return tuple(candidates)

    async def expired_instances(
        self, *, now: datetime | None, limit: int
    ) -> tuple[tuple[UUID, UUID], ...]:
        async with self._sessions() as session:
            effective_now = now if now is not None else await database_now(session, clock="wall")
            rows = await session.execute(
                select(EnvironmentInstanceRow.project_id, EnvironmentInstanceRow.id)
                .where(
                    EnvironmentInstanceRow.expires_at <= effective_now,
                    EnvironmentInstanceRow.status.in_(
                        ("requested", "building", "preparing", "ready", "failed")
                    ),
                )
                .order_by(EnvironmentInstanceRow.expires_at, EnvironmentInstanceRow.id)
                .limit(limit)
            )
            return tuple((row.project_id, row.id) for row in rows)

    async def pull_request_preview_instances(
        self, *, provider_repository_id: str, pull_request_number: int
    ) -> tuple[EnvironmentCleanupCandidate, ...]:
        async with self._sessions() as session:
            repository_rows = await session.scalars(
                select(RepositoryRow).where(
                    RepositoryRow.provider == SourceControlProvider.GITHUB.value,
                    RepositoryRow.provider_repository_id == provider_repository_id,
                )
            )
            candidates: list[EnvironmentCleanupCandidate] = []
            for repository in repository_rows:
                instances = await session.scalars(
                    select(EnvironmentInstanceRow)
                    .where(
                        EnvironmentInstanceRow.project_id == repository.project_id,
                        EnvironmentInstanceRow.source_repository_id == repository.id,
                        EnvironmentInstanceRow.pull_request_number == pull_request_number,
                        EnvironmentInstanceRow.status.in_(
                            ("requested", "building", "preparing", "ready", "failed")
                        ),
                    )
                    .order_by(EnvironmentInstanceRow.id)
                )
                candidates.extend(
                    EnvironmentCleanupCandidate(
                        environment_id=instance.id,
                        project_id=instance.project_id,
                    )
                    for instance in instances
                )
            return tuple(candidates)

    async def request_cleanup(self, *, project_id: UUID, environment_id: UUID) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(EnvironmentInstanceRow)
                .where(
                    EnvironmentInstanceRow.project_id == project_id,
                    EnvironmentInstanceRow.id == environment_id,
                )
                .with_for_update()
            )
            if row is None:
                raise WorkerFailure(
                    "environment_instance_not_found",
                    "Environment instance was not found",
                    kind="not_found",
                )
            instance = await reconstruct_environment_instance(session, row)
            if row.version != instance.version:
                raise WorkerFailure(
                    "environment_changed",
                    "Environment state changed; retry the operation",
                    kind="conflict",
                )
            if instance.build_id is not None:
                if instance.source_repository_id is None:
                    raise WorkerFailure(
                        "environment_build_invalid",
                        "Environment build source is unavailable",
                        kind="conflict",
                    )
                build_row = await session.scalar(
                    select(ImageBuildRow)
                    .where(
                        ImageBuildRow.project_id == project_id,
                        ImageBuildRow.repository_id == instance.source_repository_id,
                        ImageBuildRow.id == instance.build_id,
                    )
                    .with_for_update()
                )
                if build_row is None:
                    raise WorkerFailure(
                        "environment_build_not_found",
                        "Environment build was not found",
                        kind="not_found",
                    )
                build = image_build_from_row(build_row)
                if (
                    build.project_id != instance.project_id
                    or build.repository_id != instance.source_repository_id
                    or build.source_revision != instance.source_revision
                ):
                    raise WorkerFailure(
                        "environment_build_not_found",
                        "Environment build was not found",
                        kind="not_found",
                    )
                if build.status in {ImageBuildStatus.QUEUED, ImageBuildStatus.RUNNING}:
                    now = await database_now(session, clock="wall")
                    cancelled = build.cancel(generation=build.generation, now=now)
                    apply_image_build_lifecycle(build_row, cancelled)
            now = await database_now(session, clock="wall")
            try:
                updated = instance.request_cleanup(now=now)
            except TransitionViolation as error:
                raise WorkerFailure(
                    "environment_cleanup_conflict", error.message, kind="conflict"
                ) from error

            for resource_id in instance.resource_ids:
                resource_row = await session.scalar(
                    select(ResourceRow)
                    .where(ResourceRow.project_id == project_id, ResourceRow.id == resource_id)
                    .with_for_update()
                )
                if resource_row is None:
                    raise WorkerFailure(
                        "environment_instance_not_found",
                        "Environment instance was not found",
                        kind="not_found",
                    )
                resource = resource_from_row(resource_row)
                if resource.environment_id != instance.definition_id:
                    raise WorkerFailure(
                        "environment_instance_not_found",
                        "Environment instance was not found",
                        kind="not_found",
                    )
                if resource.status is ResourceStatus.DELETED:
                    updated = updated.confirm_resource_cleanup(
                        generation=updated.generation,
                        resource_id=resource_id,
                        project_id=project_id,
                        environment_id=instance.id,
                        absent=True,
                        now=now,
                    )
                    continue
                operation_row = await session.scalar(
                    select(ResourceOperationRow)
                    .where(
                        ResourceOperationRow.resource_id == resource_id,
                        ResourceOperationRow.resource_generation == resource.deletion_generation,
                        ResourceOperationRow.action == "delete",
                    )
                    .with_for_update()
                )
                operation = (
                    None if operation_row is None else resource_operation_from_row(operation_row)
                )
                deleting_resource, operation, enqueue = resource.request_deletion_operation(
                    operation,
                    operation_id=uuid4(),
                    now=now,
                )
                apply_resource_state(resource_row, deleting_resource)
                if enqueue:
                    if operation_row is None:
                        session.add(
                            operation_row_from_state(
                                operation, created_at=operation.next_attempt_at
                            )
                        )
                    else:
                        apply_resource_operation(operation_row, operation)
                    resource_message = resource_operation(operation.id)
                    await enqueue_outbox_message(
                        session,
                        resource_message.topic,
                        resource_message.payload,
                        message_id=resource_message.message_id,
                        available_at=operation.next_attempt_at,
                    )

            for deployment_id in instance.deployment_ids:
                deployment_row = await session.scalar(
                    select(ApplicationDeploymentRow)
                    .where(
                        ApplicationDeploymentRow.project_id == project_id,
                        ApplicationDeploymentRow.id == deployment_id,
                    )
                    .with_for_update()
                )
                if deployment_row is None:
                    raise WorkerFailure(
                        "environment_instance_not_found",
                        "Environment instance was not found",
                        kind="not_found",
                    )
                deployment = application_deployment_from_row(deployment_row)
                if deployment.project_id != project_id or deployment.environment_id != instance.id:
                    raise WorkerFailure(
                        "environment_instance_not_found",
                        "Environment instance was not found",
                        kind="not_found",
                    )
                if deployment.status is ApplicationDeploymentStatus.DELETED:
                    updated = updated.confirm_deployment_cleanup(
                        generation=updated.generation,
                        deployment_id=deployment_id,
                        project_id=project_id,
                        environment_id=instance.id,
                        absent=True,
                        now=now,
                    )
                    continue
                if deployment.status is not ApplicationDeploymentStatus.DELETING:
                    deleting = deployment.request_deletion(now=now)
                    state = application_deployment_row_from_state(deleting)
                    for field in (
                        "status",
                        "generation",
                        "version",
                        "deletion_requested_at",
                        "claim_token",
                        "claim_expires_at",
                    ):
                        setattr(deployment_row, field, getattr(state, field))
                    deployment_message = (
                        workflow_application_deploy(deleting.id, deleting.generation, version=None)
                        if deleting.execution_strategy
                        is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                        else application_deploy(deleting.id, deleting.generation)
                    )
                    await enqueue_outbox_message(
                        session,
                        deployment_message.topic,
                        deployment_message.payload,
                        message_id=deployment_message.message_id,
                        available_at=now,
                    )

            if updated != instance:
                apply_environment_instance_state(updated, row)
                await self._sync_associations(session, updated)

    @staticmethod
    async def _sync_associations(session: AsyncSession, instance: EnvironmentInstance) -> None:
        resources, deployments = environment_instance_associations(instance)
        current_resources = tuple(
            await session.scalars(
                select(EnvironmentInstanceResourceRow)
                .where(
                    EnvironmentInstanceResourceRow.project_id == instance.project_id,
                    EnvironmentInstanceResourceRow.environment_id == instance.id,
                )
                .with_for_update()
            )
        )
        desired_resources = {item.resource_id: item for item in resources}
        for item in current_resources:
            replacement = desired_resources.pop(item.resource_id, None)
            if replacement is None:
                await session.delete(item)
            else:
                item.ready = replacement.ready
                item.cleanup_pending = replacement.cleanup_pending
        session.add_all(desired_resources.values())
        current_deployments = tuple(
            await session.scalars(
                select(EnvironmentInstanceDeploymentRow)
                .where(
                    EnvironmentInstanceDeploymentRow.project_id == instance.project_id,
                    EnvironmentInstanceDeploymentRow.environment_id == instance.id,
                )
                .with_for_update()
            )
        )
        desired_deployments = {item.deployment_id: item for item in deployments}
        for deployment_row in current_deployments:
            deployment_replacement = desired_deployments.pop(deployment_row.deployment_id, None)
            if deployment_replacement is None:
                await session.delete(deployment_row)
            else:
                deployment_row.ready = deployment_replacement.ready
                deployment_row.cleanup_pending = deployment_replacement.cleanup_pending
        session.add_all(desired_deployments.values())
