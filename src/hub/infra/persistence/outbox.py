"""Transactional outbox publisher for durable resource operations."""

from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.delivery import BuildTaskScheduler, DeploymentTaskScheduler
from hub.application.interfaces.environments import PullRequestPreviewCleanupScheduler
from hub.application.interfaces.infrastructure import (
    ServerConfigurationScheduler,
    ServerVerificationScheduler,
    TerraformRunScheduler,
)
from hub.application.interfaces.resources import ResourceOperationScheduler
from hub.application.interfaces.source_preparation import SourcePreparationScheduler
from hub.application.shared.errors import ledger_unavailable
from hub.domain.delivery.build import BuildExecutionStrategy
from hub.domain.delivery.deployment import DeploymentExecutionStrategy
from hub.domain.infrastructure.terraform_run import (
    TerraformRunStage,
)
from hub.infra.persistence.models.build import BuildRow
from hub.infra.task_topics import (
    BUILD_EXECUTION,
    CUSTOMER_BUILD_CANCELLATION,
    CUSTOMER_BUILD_EXECUTION,
    CUSTOMER_DEPLOYMENT_EXECUTION,
    CUSTOMER_TERRAFORM_APPLY,
    CUSTOMER_TERRAFORM_PLAN,
    CUSTOMER_VPS_CONFIGURATION,
    CUSTOMER_VPS_VERIFICATION,
    DEPLOYMENT_EXECUTION,
    PREVIEW_DEPLOYMENT,
    PULL_REQUEST_PREVIEW_CLEANUP,
    RESOURCE_OPERATION,
    SOURCE_PREPARATION_EXECUTION,
)
from shared.outbox.repository import OutboxRepository


async def enqueue_resource_operation(
    session: AsyncSession, operation_id: UUID, available_at: datetime
) -> None:
    await OutboxRepository().enqueue(
        session,
        RESOURCE_OPERATION,
        {"operation_id": str(operation_id)},
        available_at=available_at,
    )


async def enqueue_source_preparation(
    session: AsyncSession,
    preparation_id: UUID,
    generation: int,
    available_at: datetime,
) -> None:
    await OutboxRepository().enqueue(
        session,
        SOURCE_PREPARATION_EXECUTION,
        {"preparation_id": str(preparation_id), "generation": generation},
        message_id=uuid5(
            NAMESPACE_URL, f"ownlayer:source-preparation:{preparation_id}:{generation}"
        ),
        available_at=available_at,
    )


class SqlAlchemySourcePreparationScheduler(SourcePreparationScheduler):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def schedule(
        self, preparation_id: UUID, generation: int, *, available_at: datetime
    ) -> None:
        await enqueue_source_preparation(self._session, preparation_id, generation, available_at)


async def enqueue_server_verification(
    session: AsyncSession,
    operation_id: UUID,
    available_at: datetime,
    *,
    generation: int = 0,
) -> None:
    await OutboxRepository().enqueue(
        session,
        CUSTOMER_VPS_VERIFICATION,
        {"operation_id": str(operation_id)},
        message_id=uuid5(
            NAMESPACE_URL, f"developers-hub:vps-verification:{operation_id}:{generation}"
        ),
        available_at=available_at,
    )


async def enqueue_server_configuration(
    session: AsyncSession,
    operation_id: UUID,
    available_at: datetime,
    *,
    generation: int = 0,
) -> None:
    await OutboxRepository().enqueue(
        session,
        CUSTOMER_VPS_CONFIGURATION,
        {"operation_id": str(operation_id)},
        message_id=uuid5(
            NAMESPACE_URL, f"developers-hub:vps-configuration:{operation_id}:{generation}"
        ),
        available_at=available_at,
    )


async def enqueue_terraform_run(
    session: AsyncSession,
    run_id: UUID,
    *,
    stage: TerraformRunStage,
    dispatch_generation: int,
    available_at: datetime,
) -> None:
    topic = CUSTOMER_TERRAFORM_PLAN if stage is TerraformRunStage.PLAN else CUSTOMER_TERRAFORM_APPLY
    await OutboxRepository().enqueue(
        session,
        topic,
        {"run_id": str(run_id)},
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:terraform:{run_id}:{stage.value}:{dispatch_generation}",
        ),
        available_at=available_at,
    )


class SqlAlchemyTerraformRunScheduler(TerraformRunScheduler):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def schedule(
        self,
        run_id: UUID,
        *,
        stage: TerraformRunStage,
        dispatch_generation: int,
        available_at: datetime,
    ) -> None:
        await enqueue_terraform_run(
            self._session,
            run_id,
            stage=stage,
            dispatch_generation=dispatch_generation,
            available_at=available_at,
        )


async def enqueue_build_execution(
    session: AsyncSession,
    build_id: UUID,
    generation: int,
    execution_strategy: BuildExecutionStrategy,
    available_at: datetime,
) -> None:
    topic = (
        CUSTOMER_BUILD_EXECUTION
        if execution_strategy is BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
        else BUILD_EXECUTION
    )
    await OutboxRepository().enqueue(
        session,
        topic,
        {"build_id": str(build_id), "generation": generation},
        message_id=uuid5(NAMESPACE_URL, f"developers-hub:build:{build_id}:{generation}"),
        available_at=available_at,
    )


async def enqueue_customer_build_observation(
    session: AsyncSession,
    build_id: UUID,
    generation: int,
    version: int,
    available_at: datetime,
) -> None:
    await OutboxRepository().enqueue(
        session,
        CUSTOMER_BUILD_EXECUTION,
        {"build_id": str(build_id), "generation": generation, "version": version},
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:customer-build-observation:{build_id}:{generation}:{version}",
        ),
        available_at=available_at,
    )


async def enqueue_customer_build_cancellation(
    session: AsyncSession, build_id: UUID, generation: int, available_at: datetime
) -> None:
    row = await session.execute(
        select(BuildRow.status, BuildRow.execution_strategy, BuildRow.started_at).where(
            BuildRow.id == build_id,
            BuildRow.generation == generation,
        )
    )
    state = row.one_or_none()
    if (
        state is None
        or state.status != "cancelled"
        or state.execution_strategy != BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS.value
        or state.started_at is None
    ):
        raise ValueError("Only a started customer workflow build can be cancelled externally")
    await OutboxRepository().enqueue(
        session,
        CUSTOMER_BUILD_CANCELLATION,
        {"build_id": str(build_id), "generation": generation},
        message_id=uuid5(
            NAMESPACE_URL, f"developers-hub:customer-build-cancel:{build_id}:{generation}"
        ),
        available_at=available_at,
    )


async def enqueue_deployment_execution(
    session: AsyncSession,
    deployment_id: UUID,
    generation: int,
    execution_strategy: DeploymentExecutionStrategy,
    available_at: datetime,
) -> None:
    topic = (
        CUSTOMER_DEPLOYMENT_EXECUTION
        if execution_strategy is DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
        else DEPLOYMENT_EXECUTION
    )
    await OutboxRepository().enqueue(
        session,
        topic,
        {"deployment_id": str(deployment_id), "generation": generation},
        message_id=uuid5(NAMESPACE_URL, f"developers-hub:deployment:{deployment_id}:{generation}"),
        available_at=available_at,
    )


async def enqueue_customer_deployment_observation(
    session: AsyncSession,
    deployment_id: UUID,
    generation: int,
    version: int,
    available_at: datetime,
) -> None:
    await OutboxRepository().enqueue(
        session,
        CUSTOMER_DEPLOYMENT_EXECUTION,
        {"deployment_id": str(deployment_id), "generation": generation, "version": version},
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:customer-deployment-observation:{deployment_id}:{generation}:{version}",
        ),
        available_at=available_at,
    )


def preview_deployment_message_id(environment_id: UUID, build_id: UUID) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"developers-hub:preview-deployment:{environment_id}:{build_id}",
    )


async def enqueue_preview_deployment(
    session: AsyncSession,
    *,
    project_id: UUID,
    environment_id: UUID,
    build_id: UUID,
    available_at: datetime,
) -> None:
    await OutboxRepository().enqueue(
        session,
        PREVIEW_DEPLOYMENT,
        {
            "project_id": str(project_id),
            "environment_id": str(environment_id),
            "build_id": str(build_id),
        },
        message_id=preview_deployment_message_id(environment_id, build_id),
        available_at=available_at,
    )


async def enqueue_pull_request_preview_cleanup(
    session: AsyncSession,
    *,
    provider_repository_id: str,
    pull_request_number: int,
    delivery_id: UUID,
) -> None:
    await OutboxRepository().enqueue(
        session,
        PULL_REQUEST_PREVIEW_CLEANUP,
        {
            "provider_repository_id": provider_repository_id,
            "pull_request_number": pull_request_number,
        },
        message_id=delivery_id,
    )


class SqlAlchemyResourceOperationScheduler(ResourceOperationScheduler):
    """Schedule work in the action's shared SQLAlchemy transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def schedule(self, operation_id: UUID, *, available_at: datetime) -> None:
        try:
            await enqueue_resource_operation(self._session, operation_id, available_at)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error


class SqlAlchemyServerVerificationScheduler(ServerVerificationScheduler):
    """Schedule VPS identity verification in the caller's ACTION transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def schedule(self, operation_id: UUID, *, available_at: datetime) -> None:
        try:
            await enqueue_server_verification(self._session, operation_id, available_at)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error


class SqlAlchemyServerConfigurationScheduler(ServerConfigurationScheduler):
    """Schedule VPS runtime configuration in the caller's ACTION transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def schedule(self, operation_id: UUID, *, available_at: datetime) -> None:
        try:
            await enqueue_server_configuration(self._session, operation_id, available_at)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error


class SqlAlchemyBuildTaskScheduler(BuildTaskScheduler):
    """Schedule an immutable build generation in the caller's ACTION transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def schedule(
        self,
        build_id: UUID,
        generation: int,
        *,
        execution_strategy: BuildExecutionStrategy,
        available_at: datetime,
    ) -> None:
        try:
            await enqueue_build_execution(
                self._session, build_id, generation, execution_strategy, available_at
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def schedule_external_cancellation(
        self, build_id: UUID, generation: int, *, available_at: datetime
    ) -> None:
        try:
            await enqueue_customer_build_cancellation(
                self._session, build_id, generation, available_at
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error


class SqlAlchemyDeploymentTaskScheduler(DeploymentTaskScheduler):
    """Schedule an immutable deployment generation in the caller's ACTION transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def schedule(
        self,
        deployment_id: UUID,
        generation: int,
        *,
        execution_strategy: DeploymentExecutionStrategy,
        available_at: datetime,
    ) -> None:
        try:
            await enqueue_deployment_execution(
                self._session, deployment_id, generation, execution_strategy, available_at
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error


class SqlAlchemyPullRequestPreviewCleanupScheduler(PullRequestPreviewCleanupScheduler):
    """Write verified GitHub delivery cleanup intent into the action's outbox."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def schedule(
        self,
        *,
        provider_repository_id: str,
        pull_request_number: int,
        delivery_id: UUID,
    ) -> UUID:
        try:
            await enqueue_pull_request_preview_cleanup(
                self._session,
                provider_repository_id=provider_repository_id,
                pull_request_number=pull_request_number,
                delivery_id=delivery_id,
            )
            return delivery_id
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error
