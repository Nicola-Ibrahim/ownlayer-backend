"""Map deployment rows to validated domain artifacts and specifications."""

from datetime import datetime
from uuid import UUID

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
    ApplicationEndpoint,
)
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import (
    ImageBuild,
    ImageBuildExecutionStrategy,
    ImageBuildStatus,
)
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DatabaseDependency,
    DeploymentSpecification,
    RuntimeVariable,
    SecretReference,
)
from hub.infra.persistence.delivery.application_deployment_models import ApplicationDeploymentRow
from hub.infra.persistence.delivery.image_build_models import ImageBuildRow


def image_build_from_row(row: ImageBuildRow) -> ImageBuild:
    artifact = None
    if row.artifact_id is not None:
        if (
            row.artifact_registry is None
            or row.artifact_repository is None
            or row.artifact_digest is None
            or row.artifact_created_at is None
        ):
            raise ValueError("Persisted build artifact fields are incomplete.")
        artifact = OciImageArtifact(
            id=row.artifact_id,
            build_id=row.id,
            project_id=row.project_id,
            repository_id=row.repository_id,
            source_revision=SourceRevision(row.source_commit_sha),
            configuration_digest=row.configuration_digest,
            architecture=row.architecture,
            registry=row.artifact_registry,
            image_repository=row.artifact_repository,
            digest=row.artifact_digest,
            created_at=row.artifact_created_at,
        )
    return ImageBuild(
        id=row.id,
        project_id=row.project_id,
        repository_id=row.repository_id,
        target_id=row.target_id,
        execution_strategy=ImageBuildExecutionStrategy(row.execution_strategy),
        external_workflow_run_id=row.external_workflow_run_id,
        external_cancel_confirmed_at=row.external_cancel_confirmed_at,
        source_revision=SourceRevision(row.source_commit_sha),
        configuration_digest=row.configuration_digest,
        architecture=row.architecture,
        dockerfile_path=row.dockerfile_path,
        build_context=row.build_context,
        status=ImageBuildStatus(row.status),
        generation=row.generation,
        version=row.version,
        attempts=row.attempts,
        created_at=row.created_at,
        started_at=row.started_at,
        completed_at=row.completed_at,
        provider_reference=row.provider_reference,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
        artifact=artifact,
        failure_code=row.failure_code,
        service_id=row.service_id,
        service_configuration_revision=row.service_configuration_revision,
        service_configuration=(
            specification_from_data(row.service_configuration)
            if row.service_configuration is not None
            else None
        ),
    )


def apply_image_build_lifecycle(row: ImageBuildRow, build: ImageBuild) -> None:
    """Apply mutable aggregate lifecycle fields; accepted source identity stays fixed."""
    artifact = build.artifact
    row.status = build.status.value
    row.generation = build.generation
    row.version = build.version
    row.attempts = build.attempts
    row.started_at = build.started_at
    row.completed_at = build.completed_at
    row.provider_reference = build.provider_reference
    row.claim_token = build.claim_token
    row.claim_expires_at = build.claim_expires_at
    row.execution_strategy = build.execution_strategy.value
    row.external_workflow_run_id = build.external_workflow_run_id
    row.external_cancel_confirmed_at = build.external_cancel_confirmed_at
    row.failure_code = build.failure_code
    row.artifact_id = artifact.id if artifact is not None else None
    row.artifact_registry = artifact.registry if artifact is not None else None
    row.artifact_repository = artifact.image_repository if artifact is not None else None
    row.artifact_digest = artifact.digest if artifact is not None else None
    row.artifact_created_at = artifact.created_at if artifact is not None else None


def image_build_row_from_state(build: ImageBuild) -> ImageBuildRow:
    row = ImageBuildRow(
        id=build.id,
        project_id=build.project_id,
        repository_id=build.repository_id,
        target_id=build.target_id,
        execution_strategy=build.execution_strategy.value,
        external_workflow_run_id=build.external_workflow_run_id,
        external_cancel_confirmed_at=build.external_cancel_confirmed_at,
        source_commit_sha=build.source_revision.commit_sha,
        configuration_digest=build.configuration_digest,
        architecture=build.architecture,
        dockerfile_path=build.dockerfile_path,
        build_context=build.build_context,
        status=build.status.value,
        generation=build.generation,
        version=build.version,
        attempts=build.attempts,
        created_at=build.created_at,
        started_at=build.started_at,
        completed_at=build.completed_at,
        provider_reference=build.provider_reference,
        claim_token=build.claim_token,
        claim_expires_at=build.claim_expires_at,
        failure_code=build.failure_code,
        service_id=build.service_id,
        service_configuration_revision=build.service_configuration_revision,
        service_configuration=(
            specification_to_data(build.service_configuration)
            if build.service_configuration is not None
            else None
        ),
    )
    apply_image_build_lifecycle(row, build)
    return row


def _string(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Persisted deployment {field} is malformed.")
    return value


def _optional_string(value: object, field: str) -> str | None:
    return None if value is None else _string(value, field)


def _integer(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Persisted deployment {field} is malformed.")
    return value


def _boolean(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"Persisted deployment {field} is malformed.")
    return value


def specification_from_data(data: dict[str, object]) -> DeploymentSpecification:
    health = data["health_check"]
    resources = data["resources"]
    dependencies = data["dependencies"]
    variables = data["environment"]
    if not isinstance(health, dict) or not isinstance(resources, dict):
        raise ValueError("Persisted deployment specification is malformed.")
    if not isinstance(dependencies, list) or not isinstance(variables, list):
        raise ValueError("Persisted deployment specification is malformed.")
    dependency_values = tuple(
        DatabaseDependency(
            _string(item.get("kind"), "database dependency kind"),
            _string(item.get("version"), "database dependency version"),
        )
        for item in dependencies
        if isinstance(item, dict)
    )
    if len(dependency_values) != len(dependencies):
        raise ValueError("Persisted deployment dependencies are malformed.")
    variable_values: list[RuntimeVariable] = []
    for item in variables:
        if not isinstance(item, dict):
            raise ValueError("Persisted deployment environment is malformed.")
        reference = item.get("secret_reference")
        public_value = item.get("public_value")
        variable_values.append(
            RuntimeVariable(
                name=_string(item.get("name"), "environment variable name"),
                public_value=(
                    _string(public_value, "public environment value")
                    if public_value is not None
                    else None
                ),
                secret_reference=(
                    SecretReference(UUID(_string(reference, "secret reference")))
                    if reference is not None
                    else None
                ),
            )
        )
    return DeploymentSpecification(
        service_name=_string(data.get("service_name"), "service name"),
        dockerfile=_string(data.get("dockerfile"), "Dockerfile path"),
        build_context=_string(data.get("build_context"), "build context"),
        port=_integer(data.get("port"), "application port"),
        health_check=ApplicationHealthCheck(
            path=_string(health.get("path"), "health-check path"),
            timeout_seconds=_integer(health.get("timeout_seconds"), "health-check timeout"),
        ),
        resources=ApplicationResources(
            cpu_millis=_integer(resources.get("cpu_millis"), "CPU request"),
            memory_bytes=_integer(resources.get("memory_bytes"), "memory request"),
        ),
        dependencies=dependency_values,
        environment=tuple(variable_values),
        preview_enabled=_boolean(data.get("preview_enabled"), "preview setting"),
        preview_lifetime_hours=(
            _integer(data.get("preview_lifetime_hours"), "preview lifetime")
            if data.get("preview_lifetime_hours") is not None
            else None
        ),
        target_id=_optional_string(data.get("target_id"), "target identity"),
    )


def specification_to_data(specification: DeploymentSpecification) -> dict[str, object]:
    environment = []
    for variable in specification.environment:
        value: dict[str, object] = {"name": variable.name}
        if variable.secret_reference is not None:
            value["secret_reference"] = str(variable.secret_reference.id)
        else:
            value["public_value"] = variable.public_value
        environment.append(value)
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
        "environment": environment,
        "preview_enabled": specification.preview_enabled,
        "preview_lifetime_hours": specification.preview_lifetime_hours,
        "target_id": specification.target_id,
    }


def application_deployment_from_row(row: ApplicationDeploymentRow) -> ApplicationDeployment:
    artifact = row.artifact
    if not isinstance(artifact, dict):
        raise ValueError("Persisted deployment artifact is malformed.")
    if (row.endpoint_url is None) != (row.routing_reference is None):
        raise ValueError("Persisted deployment endpoint is incomplete.")
    return ApplicationDeployment(
        id=row.id,
        project_id=row.project_id,
        environment_id=row.environment_id,
        project_environment_id=row.project_environment_id,
        repository_id=row.repository_id,
        build_id=row.build_id,
        artifact=OciImageArtifact(
            id=UUID(str(artifact["id"])),
            build_id=row.build_id,
            project_id=row.project_id,
            repository_id=row.repository_id,
            source_revision=SourceRevision(str(artifact["source_commit_sha"])),
            configuration_digest=str(artifact["configuration_digest"]),
            architecture=str(artifact["architecture"]),
            registry=str(artifact["registry"]),
            image_repository=str(artifact["image_repository"]),
            digest=str(artifact["digest"]),
            created_at=datetime.fromisoformat(str(artifact["created_at"])),
        ),
        target_id=row.target_id,
        specification=specification_from_data(row.specification),
        status=ApplicationDeploymentStatus(row.status),
        generation=row.generation,
        version=row.version,
        attempts=row.attempts,
        created_at=row.created_at,
        started_at=row.started_at,
        endpoint_observed_at=row.endpoint_observed_at,
        ready_at=row.ready_at,
        completed_at=row.completed_at,
        deletion_requested_at=row.deletion_requested_at,
        deleted_at=row.deleted_at,
        provider_reference=row.provider_reference,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
        endpoint=(
            ApplicationEndpoint(row.endpoint_url, row.routing_reference)
            if row.endpoint_url is not None and row.routing_reference is not None
            else None
        ),
        failure_code=row.failure_code,
        execution_strategy=ApplicationDeploymentExecutionStrategy(row.execution_strategy),
        external_workflow_run_id=row.external_workflow_run_id,
        next_observation_at=row.next_observation_at,
    )


def application_deployment_row_from_state(
    deployment: ApplicationDeployment,
) -> ApplicationDeploymentRow:
    artifact = deployment.artifact
    return ApplicationDeploymentRow(
        id=deployment.id,
        project_id=deployment.project_id,
        environment_id=deployment.environment_id,
        project_environment_id=deployment.project_environment_id,
        repository_id=deployment.repository_id,
        build_id=deployment.build_id,
        target_id=deployment.target_id,
        artifact={
            "id": str(artifact.id),
            "source_commit_sha": artifact.source_revision.commit_sha,
            "configuration_digest": artifact.configuration_digest,
            "architecture": artifact.architecture,
            "registry": artifact.registry,
            "image_repository": artifact.image_repository,
            "digest": artifact.digest,
            "created_at": artifact.created_at.isoformat(),
        },
        specification=specification_to_data(deployment.specification),
        status=deployment.status.value,
        generation=deployment.generation,
        version=deployment.version,
        attempts=deployment.attempts,
        created_at=deployment.created_at,
        started_at=deployment.started_at,
        endpoint_observed_at=deployment.endpoint_observed_at,
        ready_at=deployment.ready_at,
        completed_at=deployment.completed_at,
        deletion_requested_at=deployment.deletion_requested_at,
        deleted_at=deployment.deleted_at,
        provider_reference=deployment.provider_reference,
        claim_token=deployment.claim_token,
        claim_expires_at=deployment.claim_expires_at,
        endpoint_url=deployment.endpoint.url if deployment.endpoint else None,
        routing_reference=deployment.endpoint.routing_reference if deployment.endpoint else None,
        failure_code=deployment.failure_code,
        execution_strategy=deployment.execution_strategy.value,
        external_workflow_run_id=deployment.external_workflow_run_id,
        next_observation_at=deployment.next_observation_at,
    )
