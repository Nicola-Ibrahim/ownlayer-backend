"""Load locked ownership facts for policy evaluation inside the ACTION transaction."""

from dataclasses import replace
from typing import cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hub.infra.persistence.models.build import BuildRow
from hub.infra.persistence.models.deployments import DeploymentRow
from hub.infra.persistence.models.environments import EnvironmentInstanceRow
from hub.infra.persistence.models.resources import Operation, Resource
from hub.infra.persistence.models.services import ServiceRow
from hub.infra.persistence.models.source_control import (
    RepositoryAccessRow,
    RepositoryRow,
    SourceControlConnectionRow,
)
from hub.infra.persistence.models.source_preparation import SourcePreparationRow
from shared.authorization.models import AuthorizationRequest


async def target_project_id(session: AsyncSession, command_or_query: object) -> UUID | None:
    """Resolve the target's project inside the action transaction."""
    operation_id = getattr(command_or_query, "operation_id", None)
    if isinstance(operation_id, UUID):
        return cast(
            UUID | None,
            await session.scalar(
                select(Resource.project_id)
                .join(Operation, Resource.id == Operation.resource_id)
                .where(Operation.id == operation_id)
            ),
        )
    resource_id = getattr(command_or_query, "resource_id", None)
    if isinstance(resource_id, UUID):
        return cast(
            UUID | None,
            await session.scalar(select(Resource.project_id).where(Resource.id == resource_id)),
        )
    repository_id = getattr(command_or_query, "repository_id", None)
    if not isinstance(repository_id, UUID):
        repository_id = getattr(command_or_query, "source_repository_id", None)
    if isinstance(repository_id, UUID):
        return cast(
            UUID | None,
            await session.scalar(
                select(RepositoryRow.project_id).where(RepositoryRow.id == repository_id)
            ),
        )
    service_id = getattr(command_or_query, "service_id", None)
    if isinstance(service_id, UUID):
        statement = select(ServiceRow.project_id).where(ServiceRow.id == service_id)
        requested_project = getattr(command_or_query, "project_id", None)
        if isinstance(requested_project, UUID):
            statement = statement.where(ServiceRow.project_id == requested_project)
        return cast(
            UUID | None,
            await session.scalar(statement),
        )
    connector_id = getattr(command_or_query, "connector_id", None)
    if isinstance(connector_id, UUID):
        return cast(
            UUID | None,
            await session.scalar(
                select(SourceControlConnectionRow.project_id).where(
                    SourceControlConnectionRow.id == connector_id
                )
            ),
        )
    deployment_id = getattr(command_or_query, "deployment_id", None)
    if isinstance(deployment_id, UUID):
        return cast(
            UUID | None,
            await session.scalar(
                select(DeploymentRow.project_id)
                .where(DeploymentRow.id == deployment_id)
                .with_for_update(read=True)
            ),
        )
    build_id = getattr(command_or_query, "build_id", None)
    if isinstance(build_id, UUID):
        return cast(
            UUID | None,
            await session.scalar(select(BuildRow.project_id).where(BuildRow.id == build_id)),
        )
    instance_id = getattr(command_or_query, "instance_id", None)
    if isinstance(instance_id, UUID):
        return cast(
            UUID | None,
            await session.scalar(
                select(EnvironmentInstanceRow.project_id)
                .where(EnvironmentInstanceRow.id == instance_id)
                .with_for_update(read=True)
            ),
        )
    preparation_id = getattr(command_or_query, "preparation_id", None)
    if isinstance(preparation_id, UUID):
        return cast(
            UUID | None,
            await session.scalar(
                select(SourcePreparationRow.project_id).where(
                    SourcePreparationRow.id == preparation_id
                )
            ),
        )
    return None


async def trusted_ownership_facts(
    session: AsyncSession,
    command_or_query: object,
    project_id: UUID,
    facts: AuthorizationRequest,
) -> AuthorizationRequest:
    """Read existence and owner facts using only the caller's locked project target."""
    operation_id = getattr(command_or_query, "operation_id", None)
    if isinstance(operation_id, UUID):
        result = await session.execute(
            select(Operation.id, Resource.owner_id)
            .join(Resource, Resource.id == Operation.resource_id)
            .where(
                Operation.id == operation_id,
                Resource.project_id == project_id,
            )
            .with_for_update(of=Resource)
        )
        operation = result.first()
        return replace(
            facts,
            owner_id=operation.owner_id if operation is not None else None,
            target_exists=operation is not None,
        )

    resource_id = getattr(command_or_query, "resource_id", None)
    if isinstance(resource_id, UUID):
        row = await session.scalar(
            select(Resource)
            .where(
                Resource.id == resource_id,
                Resource.project_id == project_id,
            )
            .with_for_update()
        )
        return replace(
            facts,
            owner_id=row.owner_id if row is not None else None,
            target_exists=row is not None,
        )
    deployment_id = getattr(command_or_query, "deployment_id", None)
    if isinstance(deployment_id, UUID):
        exists = await session.scalar(
            select(DeploymentRow.id).where(
                DeploymentRow.id == deployment_id,
                DeploymentRow.project_id == project_id,
            )
        )
        return replace(facts, target_exists=exists is not None)
    build_id = getattr(command_or_query, "build_id", None)
    if isinstance(build_id, UUID):
        exists = await session.scalar(
            select(BuildRow.id)
            .where(BuildRow.id == build_id, BuildRow.project_id == project_id)
            .with_for_update(read=True)
        )
        return replace(facts, target_exists=exists is not None)
    instance_id = getattr(command_or_query, "instance_id", None)
    if isinstance(instance_id, UUID):
        row = await session.scalar(
            select(EnvironmentInstanceRow)
            .where(
                EnvironmentInstanceRow.id == instance_id,
                EnvironmentInstanceRow.project_id == project_id,
            )
            .with_for_update()
        )
        return replace(
            facts,
            owner_id=row.owner_id if row is not None else None,
            target_exists=row is not None,
        )
    preparation_id = getattr(command_or_query, "preparation_id", None)
    if isinstance(preparation_id, UUID):
        exists = await session.scalar(
            select(SourcePreparationRow.id).where(
                SourcePreparationRow.id == preparation_id,
                SourcePreparationRow.project_id == project_id,
            )
        )
        return replace(facts, target_exists=exists is not None)
    return facts


async def repository_role_for_operation(
    session: AsyncSession,
    *,
    project_id: UUID,
    repository_id: UUID,
    user_id: UUID,
) -> tuple[bool, str | None]:
    """Resolve repository permissions while locking the project-scoped repository target."""
    result = await session.execute(
        select(RepositoryRow.id, RepositoryAccessRow.role)
        .select_from(RepositoryRow)
        .outerjoin(
            RepositoryAccessRow,
            (RepositoryAccessRow.repository_id == RepositoryRow.id)
            & (RepositoryAccessRow.user_id == user_id),
        )
        .where(
            RepositoryRow.id == repository_id,
            RepositoryRow.project_id == project_id,
        )
        .with_for_update(read=True, of=RepositoryRow)
    )
    row = result.first()
    return (False, None) if row is None else (True, row.role)


async def deployment_repository_for_operation(
    session: AsyncSession,
    *,
    project_id: UUID,
    deployment_id: UUID,
) -> UUID | None:
    return cast(
        UUID | None,
        await session.scalar(
            select(DeploymentRow.repository_id).where(
                DeploymentRow.id == deployment_id,
                DeploymentRow.project_id == project_id,
            )
        ),
    )


async def build_repository_for_operation(
    session: AsyncSession,
    *,
    project_id: UUID,
    build_id: UUID,
) -> UUID | None:
    return cast(
        UUID | None,
        await session.scalar(
            select(BuildRow.repository_id).where(
                BuildRow.id == build_id,
                BuildRow.project_id == project_id,
            )
        ),
    )
