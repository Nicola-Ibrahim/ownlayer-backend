"""Map environment-instance rows and association records to domain state."""

from typing import Any
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DatabaseDependency,
    DeploymentSpecification,
    RuntimeVariable,
    SecretReference,
)
from hub.domain.environments.instance import EnvironmentInstance, EnvironmentInstanceStatus
from shared.infra.persistence.hub.environments.models import (
    EnvironmentInstanceDeploymentRow,
    EnvironmentInstanceResourceRow,
    EnvironmentInstanceRow,
)


def _deployment_specification_from_payload(
    payload: dict[str, Any] | None,
) -> DeploymentSpecification | None:
    if payload is None:
        return None
    return DeploymentSpecification(
        service_name=payload["service_name"],
        dockerfile=payload["dockerfile"],
        build_context=payload["build_context"],
        port=payload["port"],
        health_check=ApplicationHealthCheck(
            payload["health_check"]["path"],
            timeout_seconds=payload["health_check"]["timeout_seconds"],
        ),
        resources=ApplicationResources(
            payload["resources"]["cpu_millis"],
            payload["resources"]["memory_bytes"],
        ),
        dependencies=tuple(
            DatabaseDependency(item["kind"], item["version"]) for item in payload["dependencies"]
        ),
        environment=tuple(
            RuntimeVariable(
                name=item["name"],
                public_value=item["public_value"],
                secret_reference=(
                    SecretReference(UUID(item["secret_reference"]))
                    if item["secret_reference"] is not None
                    else None
                ),
            )
            for item in payload["environment"]
        ),
        preview_enabled=payload["preview_enabled"],
        preview_lifetime_hours=payload["preview_lifetime_hours"],
        target_id=payload["target_id"],
    )


def _deployment_specification_to_payload(
    specification: DeploymentSpecification | None,
) -> dict[str, Any] | None:
    if specification is None:
        return None
    return {
        "service_name": specification.service_name,
        "dockerfile": specification.dockerfile,
        "build_context": specification.build_context,
        "port": specification.port,
        "health_check": {
            "path": specification.health_check.path,
            "timeout_seconds": specification.health_check.timeout_seconds,
        },
        "resources": {
            "cpu_millis": specification.resources.cpu_millis,
            "memory_bytes": specification.resources.memory_bytes,
        },
        "dependencies": [
            {"kind": item.kind, "version": item.version} for item in specification.dependencies
        ],
        "environment": [
            {
                "name": item.name,
                "public_value": item.public_value,
                "secret_reference": (
                    str(item.secret_reference.id) if item.secret_reference is not None else None
                ),
            }
            for item in specification.environment
        ],
        "preview_enabled": specification.preview_enabled,
        "preview_lifetime_hours": specification.preview_lifetime_hours,
        "target_id": specification.target_id,
    }


def environment_instance_from_rows(
    row: EnvironmentInstanceRow,
    resources: tuple[EnvironmentInstanceResourceRow, ...],
    deployments: tuple[EnvironmentInstanceDeploymentRow, ...],
) -> EnvironmentInstance:
    return EnvironmentInstance(
        id=row.id,
        project_id=row.project_id,
        definition_id=row.definition_id,
        owner_id=row.owner_id,
        source_repository_id=row.source_repository_id,
        source_revision=(SourceRevision(row.source_commit_sha) if row.source_commit_sha else None),
        build_id=row.build_id,
        build_ready=row.build_ready,
        pull_request_number=row.pull_request_number,
        database_version=row.database_version,
        deployment_specification=_deployment_specification_from_payload(
            row.deployment_specification
        ),
        resource_ids=tuple(item.resource_id for item in resources),
        deployment_ids=tuple(item.deployment_id for item in deployments),
        ready_resource_ids=frozenset(item.resource_id for item in resources if item.ready),
        ready_deployment_ids=frozenset(item.deployment_id for item in deployments if item.ready),
        pending_resource_cleanup_ids=frozenset(
            item.resource_id for item in resources if item.cleanup_pending
        ),
        pending_deployment_cleanup_ids=frozenset(
            item.deployment_id for item in deployments if item.cleanup_pending
        ),
        status=EnvironmentInstanceStatus(row.status),
        generation=row.generation,
        version=row.version,
        created_at=row.created_at,
        expires_at=row.expires_at,
        completed_at=row.completed_at,
        cleanup_requested_at=row.cleanup_requested_at,
        failure_code=row.failure_code,
    )


def environment_instance_row_from_state(instance: EnvironmentInstance) -> EnvironmentInstanceRow:
    return EnvironmentInstanceRow(
        id=instance.id,
        project_id=instance.project_id,
        definition_id=instance.definition_id,
        owner_id=instance.owner_id,
        source_repository_id=instance.source_repository_id,
        source_commit_sha=(
            instance.source_revision.commit_sha if instance.source_revision else None
        ),
        build_id=instance.build_id,
        build_ready=instance.build_ready,
        pull_request_number=instance.pull_request_number,
        database_version=instance.database_version,
        deployment_specification=_deployment_specification_to_payload(
            instance.deployment_specification
        ),
        status=instance.status.value,
        generation=instance.generation,
        version=instance.version,
        created_at=instance.created_at,
        expires_at=instance.expires_at,
        completed_at=instance.completed_at,
        cleanup_requested_at=instance.cleanup_requested_at,
        failure_code=instance.failure_code,
    )


async def reconstruct_environment_instance(
    session: AsyncSession, row: EnvironmentInstanceRow
) -> EnvironmentInstance:
    return (await reconstruct_environment_instances(session, (row,)))[0]


async def reconstruct_environment_instances(
    session: AsyncSession, rows: tuple[EnvironmentInstanceRow, ...]
) -> tuple[EnvironmentInstance, ...]:
    """Rebuild environment aggregates using batched association reads."""
    if not rows:
        return ()
    by_id = {row.id: row for row in rows}
    environment_keys = tuple((row.project_id, row.id) for row in rows)
    resources = tuple(
        await session.scalars(
            select(EnvironmentInstanceResourceRow)
            .where(
                tuple_(
                    EnvironmentInstanceResourceRow.project_id,
                    EnvironmentInstanceResourceRow.environment_id,
                ).in_(environment_keys)
            )
            .order_by(
                EnvironmentInstanceResourceRow.environment_id,
                EnvironmentInstanceResourceRow.resource_id,
            )
        )
    )
    deployments = tuple(
        await session.scalars(
            select(EnvironmentInstanceDeploymentRow)
            .where(
                tuple_(
                    EnvironmentInstanceDeploymentRow.project_id,
                    EnvironmentInstanceDeploymentRow.environment_id,
                ).in_(environment_keys)
            )
            .order_by(
                EnvironmentInstanceDeploymentRow.environment_id,
                EnvironmentInstanceDeploymentRow.deployment_id,
            )
        )
    )
    resources_by_environment: dict[UUID, list[EnvironmentInstanceResourceRow]] = {
        instance_id: [] for instance_id in by_id
    }
    deployments_by_environment: dict[UUID, list[EnvironmentInstanceDeploymentRow]] = {
        instance_id: [] for instance_id in by_id
    }
    for association in resources:
        if association.project_id == by_id[association.environment_id].project_id:
            resources_by_environment[association.environment_id].append(association)
    for deployment_association in deployments:
        if (
            deployment_association.project_id
            == by_id[deployment_association.environment_id].project_id
        ):
            deployments_by_environment[deployment_association.environment_id].append(
                deployment_association
            )
    return tuple(
        environment_instance_from_rows(
            row,
            tuple(resources_by_environment[row.id]),
            tuple(deployments_by_environment[row.id]),
        )
        for row in rows
    )


def apply_environment_instance_state(
    instance: EnvironmentInstance, row: EnvironmentInstanceRow
) -> None:
    """Apply domain state to an already loaded environment ORM row."""
    updated = environment_instance_row_from_state(instance)
    for field in (
        "definition_id",
        "owner_id",
        "source_repository_id",
        "source_commit_sha",
        "build_id",
        "build_ready",
        "pull_request_number",
        "database_version",
        "deployment_specification",
        "status",
        "generation",
        "version",
        "expires_at",
        "completed_at",
        "cleanup_requested_at",
        "failure_code",
    ):
        setattr(row, field, getattr(updated, field))


def environment_instance_associations(
    instance: EnvironmentInstance,
) -> tuple[
    tuple[EnvironmentInstanceResourceRow, ...], tuple[EnvironmentInstanceDeploymentRow, ...]
]:
    resources = tuple(
        EnvironmentInstanceResourceRow(
            project_id=instance.project_id,
            environment_id=instance.id,
            resource_id=resource_id,
            ready=resource_id in instance.ready_resource_ids,
            cleanup_pending=resource_id in instance.pending_resource_cleanup_ids,
        )
        for resource_id in instance.resource_ids
    )
    deployments = tuple(
        EnvironmentInstanceDeploymentRow(
            project_id=instance.project_id,
            environment_id=instance.id,
            deployment_id=deployment_id,
            ready=deployment_id in instance.ready_deployment_ids,
            cleanup_pending=deployment_id in instance.pending_deployment_cleanup_ids,
        )
        for deployment_id in instance.deployment_ids
    )
    return resources, deployments
