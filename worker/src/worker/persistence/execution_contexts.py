"""Read the narrow Backend-owned records required by accepted Worker jobs."""

import json
from base64 import b64encode
from collections.abc import Mapping
from typing import cast
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentContextRequest,
    DeploymentEndpointContext,
    DeploymentRuntimeContext,
    DeploymentRuntimeContextRequest,
    DeploymentRuntimeVariableContext,
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
)
from ownlayer_contracts.github_access import (
    GitHubDeploymentExecutionContext,
    GitHubDeploymentExecutionRequest,
    GitHubRepositoryExecutionContext,
    GitHubRepositoryExecutionRequest,
)
from ownlayer_contracts.hosting import (
    HostingBlueprintParametersContext,
    HostingConfigurationPublicationExecutionContext,
    HostingDeliveryConfigurationExecutionContext,
    HostingDeliveryEnvironmentContext,
    HostingDeliveryServerContext,
    HostingDisconnectionExecutionContext,
    HostingExecutionContextRequest,
    HostingServiceContext,
)
from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
    ServerConfigurationCommand,
    ServerConfigurationContext,
    ServerVerificationCommand,
    ServerVerificationContext,
    TerraformExecutionCommand,
    TerraformExecutionConfiguration,
    TerraformExecutionContext,
)
from ownlayer_contracts.preview_cleanup import (
    PreviewCleanupCandidateContext,
    PreviewCleanupCandidates,
    PreviewCleanupCandidatesRequest,
    PullRequestPreviewCleanupCandidates,
    PullRequestPreviewCleanupRequest,
)
from ownlayer_contracts.resources import (
    DatabaseExecutionSpecification,
    DatabaseRuntimeContext,
    DatabaseRuntimeContextRequest,
    ResourceExecutionContext,
    ResourceExecutionContextRequest,
    VirtualMachineExecutionSpecification,
)
from ownlayer_contracts.source_control import (
    PrivateRepositoryCreationExecutionContext,
    SourceControlExecutionContextRequest,
    SourceImportExecutionContext,
    SourceImportReviewRequest,
    SourceImportReviewResult,
    SourcePreparationExecutionContext,
    SourcePreparationExecutionRequest,
    SourcePreparationObservation,
)
from worker.settings import WorkerSettings


class WorkerExecutionContextUnavailable(RuntimeError):
    """The accepted operation no longer has current authorized execution inputs."""


class SQLAlchemyWorkerExecutionContexts:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: WorkerSettings,
    ) -> None:
        self._sessions = sessions
        self._settings = settings

    async def preview_cleanup_candidates(
        self, request: PreviewCleanupCandidatesRequest
    ) -> PreviewCleanupCandidates:
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT instance.id AS environment_id, instance.project_id, "
                        "instance.pull_request_number, repository.slug AS repository_slug, "
                        "connector.installation_id "
                        "FROM environment_instances AS instance "
                        "LEFT JOIN connected_repositories AS repository "
                        "ON repository.id = instance.source_repository_id "
                        "AND repository.project_id = instance.project_id "
                        "AND repository.provider = 'github' AND repository.connected "
                        "LEFT JOIN platform_connectors AS connector "
                        "ON connector.id = repository.connector_id "
                        "AND connector.project_id = repository.project_id "
                        "AND connector.provider = 'github' AND connector.connected "
                        "WHERE instance.pull_request_number IS NOT NULL "
                        "AND instance.status IN ('requested', 'building', 'preparing', "
                        "'ready', 'failed') "
                        "AND (:after IS NULL OR instance.id > :after) "
                        "ORDER BY instance.id LIMIT :limit"
                    ),
                    {"after": request.after, "limit": request.limit},
                )
            ).mappings()
        return PreviewCleanupCandidates(
            items=tuple(
                PreviewCleanupCandidateContext(
                    environment_id=row["environment_id"],
                    project_id=row["project_id"],
                    pull_request_number=row["pull_request_number"],
                    repository_slug=row["repository_slug"],
                    installation_id=row["installation_id"],
                )
                for row in rows
            )
        )

    async def pull_request_preview_cleanup_candidates(
        self, request: PullRequestPreviewCleanupRequest
    ) -> PullRequestPreviewCleanupCandidates:
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT instance.id AS environment_id, instance.project_id "
                        "FROM environment_instances AS instance "
                        "JOIN connected_repositories AS repository "
                        "ON repository.id = instance.source_repository_id "
                        "AND repository.project_id = instance.project_id "
                        "AND repository.provider = 'github' AND repository.connected "
                        "WHERE repository.provider_repository_id = :provider_repository_id "
                        "AND instance.pull_request_number = :pull_request_number "
                        "AND instance.status IN ('requested', 'building', 'preparing', "
                        "'ready', 'failed') "
                        "ORDER BY instance.id"
                    ),
                    {
                        "provider_repository_id": request.provider_repository_id,
                        "pull_request_number": request.pull_request_number,
                    },
                )
            ).mappings()
        return PullRequestPreviewCleanupCandidates(
            items=tuple(
                PreviewCleanupCandidateContext(
                    environment_id=row["environment_id"], project_id=row["project_id"]
                )
                for row in rows
            )
        )

    async def server_verification(
        self, command: ServerVerificationCommand
    ) -> ServerVerificationContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT server.id AS server_id, server.organization_id, "
                            "server.version, "
                            "server.hostname, server.port, server.username, "
                            "server.host_key_fingerprint, server.credential_ciphertext, "
                            "server.credential_key_id "
                            "FROM customer_vps_verifications AS operation "
                            "JOIN customer_vps AS server ON server.id = operation.server_id "
                            "AND server.organization_id = operation.organization_id "
                            "WHERE operation.id = :operation_id "
                            "AND operation.dispatch_generation = :generation "
                            "AND operation.expected_server_version = :server_version "
                            "AND operation.status IN ('pending', 'running') "
                            "AND operation.deadline_at > now() "
                            "AND server.version = :server_version "
                            "AND server.credential_ciphertext IS NOT NULL "
                            "AND server.credential_key_id IS NOT NULL"
                        ),
                        {
                            "operation_id": command.operation_id,
                            "generation": command.generation,
                            "server_version": command.expected_server_version,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable("Server verification is no longer current")
        private_key = self._decrypt_server_key(cast(Mapping[str, object], row))
        return ServerVerificationContext(
            server_id=row["server_id"],
            organization_id=row["organization_id"],
            expected_server_version=row["version"],
            hostname=row["hostname"],
            port=row["port"],
            username=row["username"],
            host_key_fingerprint=row["host_key_fingerprint"],
            private_key=SecretStr(private_key),
        )

    async def image_build(
        self, request: ImageBuildExecutionContextRequest
    ) -> ImageBuildExecutionContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT id AS build_id, project_id, repository_id, generation, "
                            "version, attempts, status, source_commit_sha, "
                            "configuration_digest, architecture, "
                            "dockerfile_path, build_context, target_id, execution_strategy, "
                            "service_id, "
                            "service_configuration_revision, service_configuration, started_at, "
                            "completed_at FROM builds WHERE id = :build_id "
                            "AND generation = :generation "
                            "AND status IN ('queued', 'running', 'cancelled')"
                        ),
                        {"build_id": request.build_id, "generation": request.generation},
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable("Build execution is no longer current")
        service_configuration = row["service_configuration"]
        service_name = (
            service_configuration.get("service_name")
            if isinstance(service_configuration, Mapping)
            else None
        )
        return ImageBuildExecutionContext(
            build_id=row["build_id"],
            project_id=row["project_id"],
            repository_id=row["repository_id"],
            generation=row["generation"],
            version=row["version"],
            attempt=row["attempts"],
            status=row["status"],
            source_commit_sha=row["source_commit_sha"],
            configuration_digest=row["configuration_digest"],
            architecture=row["architecture"],
            dockerfile_path=row["dockerfile_path"],
            build_context=row["build_context"],
            target_id=row["target_id"],
            execution_strategy=row["execution_strategy"],
            service_id=row["service_id"],
            service_configuration_revision=row["service_configuration_revision"],
            service_name=service_name,
            started_at=row["started_at"],
            completed_at=row["completed_at"],
        )

    async def server_configuration(
        self, command: ServerConfigurationCommand
    ) -> ServerConfigurationContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT operation.id AS operation_id, operation.dispatch_generation, "
                            "operation.expected_server_version, operation.deployment_public_key, "
                            "server.id AS server_id, server.organization_id, server.version, "
                            "server.hostname, server.port, server.username, "
                            "server.host_key_fingerprint, server.credential_ciphertext, "
                            "server.credential_key_id "
                            "FROM customer_vps_configurations AS operation "
                            "JOIN customer_vps AS server ON server.id = operation.server_id "
                            "AND server.organization_id = operation.organization_id "
                            "WHERE operation.id = :operation_id "
                            "AND operation.dispatch_generation = :generation "
                            "AND operation.expected_server_version = :server_version "
                            "AND operation.deadline_at = :deadline_at "
                            "AND operation.status = 'pending' AND operation.deadline_at > now() "
                            "AND operation.deployment_public_key IS NOT NULL "
                            "AND server.status = 'verified' AND server.version = :server_version "
                            "AND server.credential_ciphertext IS NOT NULL "
                            "AND server.credential_key_id IS NOT NULL"
                        ),
                        {
                            "operation_id": command.operation_id,
                            "generation": command.generation,
                            "server_version": command.expected_server_version,
                            "deadline_at": command.deadline_at,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable("Server configuration is no longer current")
        private_key = self._decrypt_server_key(cast(Mapping[str, object], row))
        return ServerConfigurationContext(
            operation_id=row["operation_id"],
            generation=row["dispatch_generation"],
            expected_server_version=row["version"],
            server_id=row["server_id"],
            organization_id=row["organization_id"],
            hostname=row["hostname"],
            port=row["port"],
            username=row["username"],
            host_key_fingerprint=row["host_key_fingerprint"],
            management_private_key=SecretStr(private_key),
            deployment_public_key=row["deployment_public_key"],
        )

    async def terraform(self, command: TerraformExecutionCommand) -> TerraformExecutionContext:
        expected_status = "pending" if command.stage == "plan" else "approved"
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT run.id AS run_id, run.organization_id, "
                            "run.dispatch_generation, "
                            "run.stack_revision, run.deadline_at, run.status AS run_status, "
                            "run.plan_digest, run.plan_storage_key, run.approved_by, "
                            "stack.id AS stack_id, stack.connection_id, stack.name AS stack_name, "
                            "stack.blueprint, stack.blueprint_version, stack.configuration, "
                            "stack.status AS stack_status, "
                            "stack.revision AS current_stack_revision, "
                            "stack.version AS stack_version, stack.active_run_id, "
                            "connection.role_arn, connection.external_id, connection.region, "
                            "connection.state_bucket, connection.state_key_prefix, "
                            "connection.status AS connection_status, "
                            "connection.version AS connection_version "
                            "FROM terraform_runs AS run "
                            "JOIN terraform_stacks AS stack ON stack.id = run.stack_id "
                            "AND stack.organization_id = run.organization_id "
                            "JOIN customer_aws_connections AS connection "
                            "ON connection.id = stack.connection_id "
                            "AND connection.organization_id = stack.organization_id "
                            "WHERE run.id = :run_id "
                            "AND run.dispatch_generation = :generation "
                            "AND run.stack_revision = :stack_revision "
                            "AND run.deadline_at = :deadline_at AND run.deadline_at > now() "
                            "AND run.status = :expected_status "
                            "AND stack.revision = :stack_revision "
                            "AND stack.version = :stack_version "
                            "AND stack.status IN ('ready', 'applying') "
                            "AND connection.status = 'verified' "
                            "AND (:stage <> 'apply' OR (run.approved_by IS NOT NULL "
                            "AND run.plan_digest IS NOT NULL AND stack.active_run_id = run.id "
                            "AND stack.status = 'applying'))"
                        ),
                        {
                            "run_id": command.run_id,
                            "generation": command.generation,
                            "stack_revision": command.stack_revision,
                            "deadline_at": command.deadline_at,
                            "expected_status": expected_status,
                            "stack_version": command.expected_stack_version,
                            "stage": command.stage,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable("Terraform execution is no longer current")
        configuration = row["configuration"]
        if not isinstance(configuration, Mapping):
            raise WorkerExecutionContextUnavailable("Terraform configuration is invalid")
        return TerraformExecutionContext(
            run_id=row["run_id"],
            generation=row["dispatch_generation"],
            stage=command.stage,
            organization_id=row["organization_id"],
            stack_id=row["stack_id"],
            connection_id=row["connection_id"],
            stack_revision=row["current_stack_revision"],
            stack_version=row["stack_version"],
            connection_version=row["connection_version"],
            role_arn=row["role_arn"],
            external_id=SecretStr(row["external_id"]),
            region=row["region"],
            state_bucket=row["state_bucket"],
            state_key_prefix=row["state_key_prefix"],
            stack_name=row["stack_name"],
            blueprint=row["blueprint"],
            blueprint_version=row["blueprint_version"],
            configuration=TerraformExecutionConfiguration.model_validate(configuration),
            plan_digest=row["plan_digest"],
            plan_storage_key=row["plan_storage_key"],
            approved=row["approved_by"] is not None,
        )

    async def resource(self, request: ResourceExecutionContextRequest) -> ResourceExecutionContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT operation.id AS operation_id, operation.resource_generation, "
                            "operation.action, operation.status AS operation_status, "
                            "operation.attempts, operation.next_attempt_at, operation.deadline_at, "
                            "resource.id AS resource_id, resource.installation_id, "
                            "resource.generation, resource.desired_state, resource.template_id, "
                            "resource.target_id, resource.size_id, resource.configuration, "
                            "resource.provider_id, secret.key_id, secret.ciphertext "
                            "FROM operations AS operation "
                            "JOIN resources AS resource ON resource.id = operation.resource_id "
                            "LEFT JOIN resource_secrets AS secret "
                            "ON secret.resource_id = resource.id "
                            "WHERE operation.id = :operation_id "
                            "AND operation.status IN ('pending', 'running') "
                            "AND operation.deadline_at > now() "
                            "AND (operation.status <> 'pending' "
                            "OR operation.next_attempt_at <= now()) "
                            "AND operation.resource_generation = CASE "
                            "WHEN operation.action = 'delete' "
                            "THEN resource.generation + (resource.desired_state <> 'deleted')::int "
                            "ELSE resource.generation END"
                        ),
                        {"operation_id": request.operation_id},
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable("Resource operation is no longer executable")
        configuration = row["configuration"]
        if not isinstance(configuration, Mapping):
            raise WorkerExecutionContextUnavailable("Resource specification is invalid")
        common = {
            "template_id": row["template_id"],
            "version": str(configuration.get("version", "unknown")),
            "target_id": row["target_id"],
            "size_id": row["size_id"],
            "cpu_millis": int(configuration.get("cpu_millis", 0)),
            "memory_bytes": int(configuration.get("memory_bytes", 0)),
            "storage_bytes": int(configuration.get("storage_bytes", 0)),
        }
        specification_type = configuration.get("specification_type")
        resource_specification: (
            DatabaseExecutionSpecification | VirtualMachineExecutionSpecification
        )
        if specification_type == "virtual_machine":
            resource_specification = VirtualMachineExecutionSpecification(
                kind="virtual_machine",
                **common,
                image_id=str(configuration.get("image_id", "")),
                image_owner_id=str(configuration.get("image_owner_id", "")),
                network_profile_id=str(configuration.get("network_profile_id", "")),
            )
        elif specification_type in (None, "database"):
            resource_specification = DatabaseExecutionSpecification(kind="database", **common)
        else:
            raise WorkerExecutionContextUnavailable("Resource specification is unsupported")
        credentials = None
        if row["action"] != "delete" and isinstance(
            resource_specification, DatabaseExecutionSpecification
        ):
            credentials = self._decrypt_resource_credentials(cast(Mapping[str, object], row))
        return ResourceExecutionContext(
            operation_id=row["operation_id"],
            resource_id=row["resource_id"],
            installation_id=row["installation_id"],
            generation=row["resource_generation"],
            attempt=row["attempts"],
            next_attempt_at=row["next_attempt_at"],
            deadline_at=row["deadline_at"],
            action=row["action"],
            target_id=row["target_id"],
            specification=resource_specification,
            provider_id=row["provider_id"],
            database_user=None if credentials is None else credentials["user"],
            database_name=None if credentials is None else credentials["database"],
            database_password=(None if credentials is None else SecretStr(credentials["password"])),
            database_administrator_password=(
                None if credentials is None else SecretStr(credentials["administrator_password"])
            ),
        )

    async def database_runtime(
        self, request: DatabaseRuntimeContextRequest
    ) -> DatabaseRuntimeContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT resource.id AS resource_id, resource.installation_id, "
                            "resource.generation, resource.target_id, resource.provider_id, "
                            "resource.template_id, resource.configuration, secret.key_id, "
                            "secret.ciphertext "
                            "FROM environment_instances AS environment "
                            "JOIN environment_instance_deployments AS deployment "
                            "ON deployment.project_id = environment.project_id "
                            "AND deployment.environment_id = environment.id "
                            "JOIN environment_instance_resources AS association "
                            "ON association.project_id = environment.project_id "
                            "AND association.environment_id = environment.id "
                            "JOIN resources AS resource ON resource.id = association.resource_id "
                            "AND resource.project_id = association.project_id "
                            "JOIN resource_secrets AS secret ON secret.resource_id = resource.id "
                            "WHERE environment.project_id = :project_id "
                            "AND environment.id = :environment_id "
                            "AND deployment.deployment_id = :deployment_id "
                            "AND deployment.ready = true AND deployment.cleanup_pending = false "
                            "AND environment.status = 'preparing' "
                            "AND environment.database_version = :database_version "
                            "AND association.resource_id = :resource_id "
                            "AND association.ready = true AND association.cleanup_pending = false "
                            "AND resource.environment_id = environment.definition_id "
                            "AND resource.status = 'ready' AND resource.desired_state = 'running' "
                            "AND resource.template_id = 'postgres' "
                            "AND resource.target_id = :target_id "
                            "AND resource.configuration ->> 'version' = :database_version "
                            "AND resource.expires_at > now()"
                        ),
                        {
                            "project_id": request.project_id,
                            "environment_id": request.environment_id,
                            "deployment_id": request.deployment_id,
                            "resource_id": request.resource_id,
                            "target_id": request.target_id,
                            "database_version": request.database_version,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable("Deployment database is unavailable")
        credentials = self._decrypt_resource_credentials(cast(Mapping[str, object], row))
        provider_id = row["provider_id"]
        if not isinstance(provider_id, str) or not provider_id:
            raise WorkerExecutionContextUnavailable("Deployment database is unavailable")
        return DatabaseRuntimeContext(
            resource_id=row["resource_id"],
            installation_id=row["installation_id"],
            generation=row["generation"],
            target_id=row["target_id"],
            provider_id=provider_id,
            database_user=credentials["user"],
            database_name=credentials["database"],
            database_password=SecretStr(credentials["password"]),
        )

    async def private_repository_creation(
        self, request: SourceControlExecutionContextRequest
    ) -> PrivateRepositoryCreationExecutionContext | None:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT creation.id AS creation_id, creation.project_id, "
                            "creation.connector_id, creation.installation_id, "
                            "creation.account_login, "
                            "creation.github_user_id, creation.github_user_login, creation.name, "
                            "creation.description FROM private_repository_creations AS creation "
                            "JOIN platform_connectors AS connector "
                            "ON connector.id = creation.connector_id "
                            "AND connector.project_id = creation.project_id "
                            "WHERE creation.id = :operation_id AND creation.status = 'pending' "
                            "AND connector.provider = 'github' AND connector.connected = true "
                            "AND connector.installation_id = creation.installation_id "
                            "AND lower(connector.account_login) = lower(creation.account_login) "
                            "AND connector.github_user_id = creation.github_user_id "
                            "AND lower(connector.github_user_login) = "
                            "lower(creation.github_user_login)"
                        ),
                        {"operation_id": request.operation_id},
                    )
                )
                .mappings()
                .one_or_none()
            )
        return None if row is None else PrivateRepositoryCreationExecutionContext(**row)

    async def source_import(
        self, request: SourceControlExecutionContextRequest
    ) -> SourceImportExecutionContext | None:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT imported.id AS import_id, imported.project_id, "
                            "imported.connector_id, imported.installation_id, "
                            "imported.account_login, "
                            "imported.github_user_id, imported.github_user_login, "
                            "imported.archive_sha256, imported.repository_name, "
                            "imported.description, "
                            "archive.content FROM source_imports AS imported "
                            "JOIN source_import_archives AS archive "
                            "ON archive.import_id = imported.id "
                            "JOIN platform_connectors AS connector "
                            "ON connector.id = imported.connector_id "
                            "AND connector.project_id = imported.project_id "
                            "WHERE imported.id = :operation_id AND imported.status = 'pending' "
                            "AND connector.provider = 'github' AND connector.connected = true "
                            "AND connector.installation_id = imported.installation_id "
                            "AND lower(connector.account_login) = lower(imported.account_login) "
                            "AND connector.github_user_id = imported.github_user_id "
                            "AND lower(connector.github_user_login) = "
                            "lower(imported.github_user_login)"
                        ),
                        {"operation_id": request.operation_id},
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        return SourceImportExecutionContext(
            import_id=row["import_id"],
            project_id=row["project_id"],
            connector_id=row["connector_id"],
            installation_id=row["installation_id"],
            account_login=row["account_login"],
            github_user_id=row["github_user_id"],
            github_user_login=row["github_user_login"],
            archive_sha256=row["archive_sha256"],
            repository_name=row["repository_name"],
            description=row["description"],
            archive=b64encode(row["content"]),
        )

    async def source_preparation(
        self, request: SourcePreparationExecutionRequest
    ) -> SourcePreparationExecutionContext | None:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT preparation.id AS preparation_id, preparation.generation, "
                            "preparation.project_id, preparation.repository_id, "
                            "connector.installation_id, repository.slug AS repository_slug, "
                            "preparation.requested_ref, preparation.application_module, "
                            "preparation.dependency_manifest_path "
                            "FROM source_preparations AS preparation "
                            "JOIN connected_repositories AS repository "
                            "ON repository.id = preparation.repository_id "
                            "AND repository.project_id = preparation.project_id "
                            "JOIN platform_connectors AS connector "
                            "ON connector.id = repository.connector_id "
                            "AND connector.project_id = repository.project_id "
                            "WHERE preparation.id = :preparation_id "
                            "AND preparation.project_id = :project_id "
                            "AND preparation.generation = :generation "
                            "AND preparation.status = 'pending' "
                            "AND preparation.next_attempt_at <= now() "
                            "AND preparation.deadline_at > now() "
                            "AND repository.provider = 'github' AND repository.connected = true "
                            "AND connector.provider = 'github' AND connector.connected = true "
                            "AND connector.installation_id IS NOT NULL"
                        ),
                        {
                            "preparation_id": request.preparation_id,
                            "project_id": request.project_id,
                            "generation": request.generation,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
        return None if row is None else SourcePreparationExecutionContext(**row)

    async def review_source_import(
        self, request: SourceImportReviewRequest
    ) -> SourceImportReviewResult:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT archive_sha256, status, exclude_paths, approved_warning_paths "
                            "FROM source_imports WHERE id = :import_id"
                        ),
                        {"import_id": request.import_id},
                    )
                )
                .mappings()
                .one_or_none()
            )
        if (
            row is None
            or row["status"] != "pending"
            or row["archive_sha256"] != request.archive_sha256
        ):
            raise WorkerExecutionContextUnavailable("Source import review is no longer current")
        file_warnings = {item.path: item.warnings for item in request.files}
        excluded = set(row["exclude_paths"])
        approved = set(row["approved_warning_paths"])
        if (
            len(excluded) != len(row["exclude_paths"])
            or len(approved) != len(row["approved_warning_paths"])
            or not excluded <= file_warnings.keys()
        ):
            raise WorkerExecutionContextUnavailable("Source import review decisions are invalid")
        warning_paths = {path for path, warnings in file_warnings.items() if warnings}
        metadata_paths = {
            path for path, warnings in file_warnings.items() if "repository_metadata" in warnings
        }
        if (
            approved & excluded
            or approved - warning_paths
            or warning_paths != (approved | (warning_paths & excluded))
            or not metadata_paths <= excluded
        ):
            raise WorkerExecutionContextUnavailable("Source import review decisions are invalid")
        paths = tuple(sorted(file_warnings.keys() - excluded))
        if not paths or ".developers-hub/source-import.json" in paths:
            raise WorkerExecutionContextUnavailable("Source import review decisions are invalid")
        return SourceImportReviewResult(paths=paths)

    async def github_repository(
        self, request: GitHubRepositoryExecutionRequest
    ) -> GitHubRepositoryExecutionContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT repository.slug, repository.default_branch, "
                            "connector.installation_id FROM connected_repositories AS repository "
                            "JOIN platform_connectors AS connector "
                            "ON connector.id = repository.connector_id "
                            "AND connector.project_id = repository.project_id "
                            "WHERE repository.project_id = :project_id "
                            "AND repository.id = :repository_id AND repository.provider = 'github' "
                            "AND repository.connected = true AND connector.provider = 'github' "
                            "AND connector.connected = true "
                            "AND connector.installation_id IS NOT NULL"
                        ),
                        {"project_id": request.project_id, "repository_id": request.repository_id},
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable(
                "GitHub repository authorization is unavailable"
            )
        return GitHubRepositoryExecutionContext(**row)

    async def github_deployment(
        self, request: GitHubDeploymentExecutionRequest
    ) -> GitHubDeploymentExecutionContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT repository.slug, repository.default_branch, "
                            "connector.installation_id, environment.id AS environment_id, "
                            "environment.name AS environment_name, environment.domain, "
                            "onboarding.configuration_head_commit_sha "
                            "FROM connected_repositories AS repository "
                            "JOIN platform_connectors AS connector "
                            "ON connector.id = repository.connector_id "
                            "AND connector.project_id = repository.project_id "
                            "JOIN project_environments AS environment "
                            "ON environment.project_id = repository.project_id "
                            "JOIN project_onboardings AS onboarding "
                            "ON onboarding.project_id = repository.project_id "
                            "JOIN services AS service "
                            "ON service.project_id = repository.project_id "
                            "AND service.id = onboarding.service_id "
                            "AND service.repository_id = repository.id "
                            "WHERE repository.project_id = :project_id "
                            "AND repository.id = :repository_id AND repository.provider = 'github' "
                            "AND repository.connected = true AND connector.provider = 'github' "
                            "AND connector.connected = true "
                            "AND connector.installation_id IS NOT NULL "
                            "AND environment.id = :environment_id "
                            "AND environment.lifetime = 'persistent' "
                            "AND environment.customer_server_id IS NOT NULL "
                            "AND environment.domain IS NOT NULL "
                            "AND onboarding.stage = 'delivery_configured' "
                            "AND onboarding.configuration_head_commit_sha IS NOT NULL "
                            "AND ((environment.id = onboarding.development_environment_id "
                            "AND environment.name = 'development' "
                            "AND environment.customer_server_id = "
                            "onboarding.development_server_id) "
                            "OR (environment.id = onboarding.production_environment_id "
                            "AND environment.name = 'production' "
                            "AND environment.customer_server_id = onboarding.production_server_id))"
                        ),
                        {
                            "project_id": request.project_id,
                            "repository_id": request.repository_id,
                            "environment_id": request.environment_id,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable(
                "GitHub deployment authorization is unavailable"
            )
        return GitHubDeploymentExecutionContext.model_validate(
            {
                "slug": row["slug"],
                "default_branch": row["default_branch"],
                "installation_id": row["installation_id"],
                "environment": {
                    "environment_id": row["environment_id"],
                    "name": row["environment_name"],
                    "domain": row["domain"],
                },
                "configuration_commit_sha": row["configuration_head_commit_sha"],
            },
            strict=True,
        )

    async def customer_workflow_deployment(
        self, request: CustomerWorkflowDeploymentContextRequest
    ) -> CustomerWorkflowDeploymentContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT id AS deployment_id, project_id, repository_id, build_id, "
                            "project_environment_id, generation, version, attempts, status, "
                            "artifact, "
                            "specification FROM deployments WHERE id = :deployment_id "
                            "AND generation = :generation AND execution_strategy = "
                            "'customer_github_actions' AND project_environment_id IS NOT NULL "
                            "AND status IN ('requested', 'deploying', 'verifying')"
                        ),
                        {"deployment_id": request.deployment_id, "generation": request.generation},
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable(
                "Customer deployment workflow is no longer current"
            )
        artifact = row["artifact"]
        specification = row["specification"]
        if not isinstance(artifact, Mapping) or not isinstance(specification, Mapping):
            raise WorkerExecutionContextUnavailable("Customer deployment inputs are invalid")
        return CustomerWorkflowDeploymentContext.model_validate(
            {
                "deployment_id": row["deployment_id"],
                "project_id": row["project_id"],
                "repository_id": row["repository_id"],
                "build_id": row["build_id"],
                "project_environment_id": row["project_environment_id"],
                "generation": row["generation"],
                "version": row["version"],
                "attempt": row["attempts"],
                "status": row["status"],
                "source_commit_sha": artifact.get("source_commit_sha"),
                "configuration_digest": artifact.get("configuration_digest"),
                "image_digest": artifact.get("digest"),
                "service_name": specification.get("service_name"),
                "external_workflow_run_id": None,
            },
            strict=True,
        )

    async def deployment_runtime(
        self, request: DeploymentRuntimeContextRequest
    ) -> DeploymentRuntimeContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT deployment.id AS deployment_id, deployment.project_id, "
                            "deployment.environment_id, deployment.repository_id, "
                            "deployment.build_id, "
                            "deployment.generation, deployment.version, deployment.attempts, "
                            "deployment.status, deployment.execution_strategy, "
                            "deployment.target_id, "
                            "deployment.artifact, deployment.specification, "
                            "deployment.endpoint_url, "
                            "deployment.routing_reference, "
                            "environment.status AS environment_status, "
                            "environment.database_version FROM deployments AS deployment "
                            "JOIN environment_instances AS environment "
                            "ON environment.project_id = deployment.project_id "
                            "AND environment.id = deployment.environment_id "
                            "JOIN environment_instance_deployments AS association "
                            "ON association.project_id = environment.project_id "
                            "AND association.environment_id = environment.id "
                            "AND association.deployment_id = deployment.id "
                            "WHERE deployment.id = :deployment_id "
                            "AND deployment.generation = :generation "
                            "AND deployment.execution_strategy = 'hub_managed' "
                            "AND deployment.environment_id IS NOT NULL "
                            "AND deployment.target_id IS NOT NULL "
                            "AND deployment.status IN ('requested', 'deploying', "
                            "'verifying', 'deleting')"
                        ),
                        {"deployment_id": request.deployment_id, "generation": request.generation},
                    )
                )
                .mappings()
                .one_or_none()
            )
            resource_rows = (
                (
                    await session.execute(
                        text(
                            "SELECT resource_id, ready, cleanup_pending "
                            "FROM environment_instance_resources WHERE project_id = :project_id "
                            "AND environment_id = :environment_id"
                        ),
                        {
                            "project_id": None if row is None else row["project_id"],
                            "environment_id": None if row is None else row["environment_id"],
                        },
                    )
                )
                .mappings()
                .all()
                if row is not None
                else []
            )
        if row is None:
            raise WorkerExecutionContextUnavailable("Deployment execution is no longer current")
        artifact = row["artifact"]
        specification = row["specification"]
        if not isinstance(artifact, Mapping) or not isinstance(specification, Mapping):
            raise WorkerExecutionContextUnavailable("Deployment inputs are invalid")
        status = "deploying" if row["status"] == "requested" else row["status"]
        database_version = None
        variables: list[DeploymentRuntimeVariableContext] = []
        if status != "deleting":
            dependencies = specification.get("dependencies")
            if (
                row["environment_status"] != "preparing"
                or not resource_rows
                or any(not item["ready"] or item["cleanup_pending"] for item in resource_rows)
            ):
                raise WorkerExecutionContextUnavailable("Deployment environment is not ready")
            if not isinstance(dependencies, list):
                raise WorkerExecutionContextUnavailable("Deployment dependencies are invalid")
            expected_dependencies = (
                [{"kind": "postgres", "version": row["database_version"]}]
                if row["database_version"] is not None
                else []
            )
            if (
                dependencies != expected_dependencies
                or (row["database_version"] is not None and len(resource_rows) != 1)
                or (row["database_version"] is None and resource_rows)
            ):
                raise WorkerExecutionContextUnavailable("Deployment dependencies are stale")
            environment = specification.get("environment")
            if not isinstance(environment, list):
                raise WorkerExecutionContextUnavailable("Deployment environment is invalid")
            for variable in environment:
                if not isinstance(variable, Mapping) or not isinstance(variable.get("name"), str):
                    raise WorkerExecutionContextUnavailable("Deployment environment is invalid")
                reference = variable.get("secret_reference")
                public_value = variable.get("public_value")
                if reference is not None:
                    if (
                        variable["name"] != "DATABASE_URL"
                        or row["database_version"] is None
                        or str(reference) != str(resource_rows[0]["resource_id"])
                    ):
                        raise WorkerExecutionContextUnavailable(
                            "Deployment secret reference is invalid"
                        )
                    variables.append(
                        DeploymentRuntimeVariableContext(
                            name=variable["name"],
                            resource_id=resource_rows[0]["resource_id"],
                        )
                    )
                else:
                    variables.append(
                        DeploymentRuntimeVariableContext(
                            name=variable["name"],
                            public_value=public_value,
                        )
                    )
            if bool(row["database_version"]) != any(
                value.resource_id is not None for value in variables
            ):
                raise WorkerExecutionContextUnavailable("Deployment database reference is invalid")
            database_version = row["database_version"]
        health_check = specification.get("health_check")
        resources = specification.get("resources")
        if not isinstance(health_check, Mapping) or not isinstance(resources, Mapping):
            raise WorkerExecutionContextUnavailable("Deployment health inputs are invalid")
        endpoint = None
        if status == "verifying":
            endpoint = DeploymentEndpointContext(
                url=row["endpoint_url"],
                routing_reference=row["routing_reference"],
            )
        return DeploymentRuntimeContext.model_validate(
            {
                "deployment_id": row["deployment_id"],
                "project_id": row["project_id"],
                "environment_id": row["environment_id"],
                "repository_id": row["repository_id"],
                "build_id": row["build_id"],
                "generation": row["generation"],
                "version": row["version"],
                "attempt": row["attempts"],
                "status": status,
                "target_id": row["target_id"],
                "image_registry": artifact.get("registry"),
                "image_repository": artifact.get("image_repository"),
                "image_digest": artifact.get("digest"),
                "source_commit_sha": artifact.get("source_commit_sha"),
                "configuration_digest": artifact.get("configuration_digest"),
                "service_name": specification.get("service_name"),
                "port": specification.get("port"),
                "cpu_millis": resources.get("cpu_millis"),
                "memory_bytes": resources.get("memory_bytes"),
                "health_path": health_check.get("path"),
                "health_timeout_seconds": health_check.get("timeout_seconds"),
                "endpoint": endpoint,
                "database_version": database_version,
                "variables": tuple(variables),
            },
            strict=True,
        )

    async def hosting_configuration_publication(
        self, request: HostingExecutionContextRequest
    ) -> HostingConfigurationPublicationExecutionContext:
        row = await self._hosting_execution_row(request, "configuration_publishing")
        if (
            row is None
            or row["parameters"] is None
            or row["blueprint_id"] is None
            or row["blueprint_version"] is None
            or row["source_preparation_id"] is None
            or row["source_commit_sha"] is None
            or row["preparation_status"] != "succeeded"
            or row["inspection"] is None
        ):
            raise WorkerExecutionContextUnavailable("Hosting publication is no longer current")
        parameters = self._hosting_parameters(row)
        service = self._hosting_service(row)
        if parameters.service_configuration_revision != service.configuration_revision:
            raise WorkerExecutionContextUnavailable("Hosting service configuration changed")
        specification = service.specification
        if any(dependency.kind != "postgres" for dependency in specification.dependencies):
            raise WorkerExecutionContextUnavailable("Hosting dependencies are unsupported")
        inspection = SourcePreparationObservation.model_validate(row["inspection"], strict=True)
        if inspection.commit_sha != row["source_commit_sha"]:
            raise WorkerExecutionContextUnavailable("Hosting source preparation is stale")
        return HostingConfigurationPublicationExecutionContext.model_validate(
            {
                "project_id": row["project_id"],
                "revision": row["revision"],
                "blueprint_id": row["blueprint_id"],
                "blueprint_version": row["blueprint_version"],
                "parameters": parameters,
                "service": service,
                "repository_slug": row["repository_slug"],
                "default_branch": row["default_branch"],
                "installation_id": row["installation_id"],
                "source_commit_sha": row["source_commit_sha"],
                "source_inspection": inspection,
            },
            strict=True,
        )

    async def hosting_disconnection(
        self, request: HostingExecutionContextRequest
    ) -> HostingDisconnectionExecutionContext:
        row = await self._hosting_execution_row(request, "delivery_disconnecting")
        if row is None:
            raise WorkerExecutionContextUnavailable("Hosting disconnection is no longer current")
        return HostingDisconnectionExecutionContext.model_validate(
            {
                "project_id": row["project_id"],
                "revision": row["revision"],
                "repository_slug": row["repository_slug"],
                "installation_id": row["installation_id"],
            },
            strict=True,
        )

    async def hosting_delivery_configuration(
        self, request: HostingExecutionContextRequest
    ) -> HostingDeliveryConfigurationExecutionContext:
        row = await self._hosting_execution_row(request, "delivery_configuring")
        if row is None or row["parameters"] is None:
            raise WorkerExecutionContextUnavailable("Hosting delivery is no longer current")
        parameters = self._hosting_parameters(row)
        async with self._sessions() as session:
            environments = (
                (
                    await session.execute(
                        text(
                            "SELECT id, name, lifetime, customer_server_id, domain "
                            "FROM project_environments WHERE project_id = :project_id "
                            "AND id IN (:development_id, :production_id)"
                        ),
                        {
                            "project_id": request.project_id,
                            "development_id": parameters.development_environment_id,
                            "production_id": parameters.production_environment_id,
                        },
                    )
                )
                .mappings()
                .all()
            )
            servers = (
                (
                    await session.execute(
                        text(
                            "SELECT server.id AS server_id, server.version, server.status, "
                            "configuration.status AS configuration_status, "
                            "configuration.expected_server_version "
                            "FROM customer_vps AS server "
                            "LEFT JOIN LATERAL (SELECT status, expected_server_version "
                            "FROM customer_vps_configurations AS operation "
                            "WHERE operation.organization_id = server.organization_id "
                            "AND operation.server_id = server.id "
                            "ORDER BY operation.created_at DESC LIMIT 1) AS configuration ON true "
                            "WHERE server.organization_id = :organization_id "
                            "AND server.id IN (:development_id, :production_id)"
                        ),
                        {
                            "organization_id": row["organization_id"],
                            "development_id": parameters.development_server_id,
                            "production_id": parameters.production_server_id,
                        },
                    )
                )
                .mappings()
                .all()
            )
        environment_by_id = {item["id"]: item for item in environments}
        server_by_id = {item["server_id"]: item for item in servers}
        environment_contexts: list[HostingDeliveryEnvironmentContext] = []
        reviewer_value = row["production_reviewer_ids"]
        if reviewer_value is None:
            reviewer_value = ()
        if not isinstance(reviewer_value, (list, tuple)) or not all(
            isinstance(value, UUID) for value in reviewer_value
        ):
            raise WorkerExecutionContextUnavailable("Hosting reviewer identities are invalid")
        environments_to_check: tuple[tuple[UUID, UUID, str, str, tuple[UUID, ...]], ...] = (
            (
                parameters.development_environment_id,
                parameters.development_server_id,
                "development",
                parameters.development_domain,
                (),
            ),
            (
                parameters.production_environment_id,
                parameters.production_server_id,
                "production",
                parameters.production_domain,
                tuple(reviewer_value),
            ),
        )
        for environment_id, server_id, name, domain, reviewer_ids in environments_to_check:
            environment = environment_by_id.get(environment_id)
            if (
                environment is None
                or environment["name"] != name
                or environment["lifetime"] != "persistent"
                or environment["customer_server_id"] != server_id
                or environment["domain"] != domain
            ):
                raise WorkerExecutionContextUnavailable("Hosting environment assignment changed")
            environment_contexts.append(
                HostingDeliveryEnvironmentContext.model_validate(
                    {
                        "environment_id": environment_id,
                        "server_id": server_id,
                        "name": name,
                        "domain": domain,
                        "required_reviewer_ids": reviewer_ids,
                        "ssh_username": "developers-hub-deploy",
                    },
                    strict=True,
                )
            )
        server_contexts: list[HostingDeliveryServerContext] = []
        for server_id in (parameters.development_server_id, parameters.production_server_id):
            server = server_by_id.get(server_id)
            if server is None:
                raise WorkerExecutionContextUnavailable("Hosting server assignment changed")
            server_contexts.append(
                HostingDeliveryServerContext(
                    server_id=server_id,
                    server_version=server["version"],
                    verified=server["status"] == "verified",
                    configuration_succeeded=(
                        server["configuration_status"] == "succeeded"
                        and server["expected_server_version"] == server["version"]
                    ),
                )
            )
        return HostingDeliveryConfigurationExecutionContext.model_validate(
            {
                "project_id": request.project_id,
                "revision": row["revision"],
                "repository_slug": row["repository_slug"],
                "installation_id": row["installation_id"],
                "environments": (environment_contexts[0], environment_contexts[1]),
                "servers": (server_contexts[0], server_contexts[1]),
            },
            strict=True,
        )

    async def hosting_server_credential(
        self, request: HostingServerCredentialContextRequest
    ) -> HostingServerCredentialContext:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT server.id AS server_id, server.organization_id, "
                            "server.version, "
                            "server.hostname, server.port, server.username, "
                            "server.host_key_fingerprint, server.credential_ciphertext, "
                            "server.credential_key_id, operation.expected_server_version "
                            "FROM project_onboardings AS onboarding "
                            "JOIN customer_vps AS server ON server.organization_id = "
                            "onboarding.organization_id "
                            "LEFT JOIN LATERAL (SELECT status, expected_server_version "
                            "FROM customer_vps_configurations AS configuration "
                            "WHERE configuration.organization_id = server.organization_id "
                            "AND configuration.server_id = server.id "
                            "ORDER BY configuration.created_at DESC LIMIT 1) AS operation ON true "
                            "WHERE onboarding.project_id = :project_id "
                            "AND onboarding.revision = :revision "
                            "AND onboarding.stage = 'delivery_configuring' "
                            "AND server.id = :server_id "
                            "AND server.id IN (onboarding.development_server_id, "
                            "onboarding.production_server_id) "
                            "AND server.version = :server_version AND server.status = 'verified' "
                            "AND operation.status = 'succeeded' "
                            "AND operation.expected_server_version = server.version "
                            "AND server.credential_ciphertext IS NOT NULL "
                            "AND server.credential_key_id IS NOT NULL"
                        ),
                        {
                            "project_id": request.project_id,
                            "revision": request.onboarding_revision,
                            "server_id": request.server_id,
                            "server_version": request.expected_server_version,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise WorkerExecutionContextUnavailable("Hosting server credentials are unavailable")
        private_key = self._decrypt_server_key(cast(Mapping[str, object], row))
        return HostingServerCredentialContext(
            project_id=request.project_id,
            onboarding_revision=request.onboarding_revision,
            server_id=row["server_id"],
            expected_server_version=row["version"],
            hostname=row["hostname"],
            port=row["port"],
            username=row["username"],
            host_key_fingerprint=row["host_key_fingerprint"],
            private_key=SecretStr(private_key),
        )

    async def _hosting_execution_row(
        self, request: HostingExecutionContextRequest, stage: str
    ) -> Mapping[str, object] | None:
        async with self._sessions() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT onboarding.project_id, onboarding.organization_id, "
                            "onboarding.revision, onboarding.stage, onboarding.blueprint_id, "
                            "onboarding.blueprint_version, onboarding.parameters, "
                            "onboarding.source_preparation_id, onboarding.source_commit_sha, "
                            "onboarding.configuration_head_commit_sha, "
                            "onboarding.production_reviewer_ids, service.id AS service_id, "
                            "onboarding.development_environment_id, "
                            "onboarding.production_environment_id, "
                            "onboarding.development_server_id, onboarding.production_server_id, "
                            "service.repository_id, service.configuration_revision, "
                            "service.specification, repository.slug AS repository_slug, "
                            "repository.default_branch, connector.installation_id, "
                            "preparation.status AS preparation_status, preparation.inspection "
                            "FROM project_onboardings AS onboarding "
                            "JOIN services AS service "
                            "ON service.project_id = onboarding.project_id "
                            "AND service.id = onboarding.service_id "
                            "JOIN connected_repositories AS repository "
                            "ON repository.project_id = service.project_id "
                            "AND repository.id = service.repository_id "
                            "JOIN platform_connectors AS connector "
                            "ON connector.project_id = repository.project_id "
                            "AND connector.id = repository.connector_id "
                            "LEFT JOIN source_preparations AS preparation "
                            "ON preparation.project_id = onboarding.project_id "
                            "AND preparation.id = onboarding.source_preparation_id "
                            "WHERE onboarding.project_id = :project_id "
                            "AND onboarding.revision = :revision AND onboarding.stage = :stage "
                            "AND connector.provider = 'github' AND connector.connected = true "
                            "AND connector.installation_id IS NOT NULL "
                            "AND repository.provider = 'github' AND repository.connected = true "
                            "AND service.configuration_revision = "
                            "(onboarding.parameters ->> 'service_configuration_revision')::integer"
                        ),
                        {
                            "project_id": request.project_id,
                            "revision": request.revision,
                            "stage": stage,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
        return None if row is None else cast(Mapping[str, object], row)

    @staticmethod
    def _hosting_parameters(row: Mapping[str, object]) -> HostingBlueprintParametersContext:
        parameters = row["parameters"]
        if not isinstance(parameters, Mapping):
            raise WorkerExecutionContextUnavailable("Hosting parameters are unavailable")
        return HostingBlueprintParametersContext.model_validate(
            {
                "service_id": row["service_id"],
                "development_environment_id": row["development_environment_id"],
                "production_environment_id": row["production_environment_id"],
                "development_server_id": row["development_server_id"],
                "production_server_id": row["production_server_id"],
                "development_domain": parameters.get("development_domain"),
                "production_domain": parameters.get("production_domain"),
                "development_host_key_fingerprint": parameters.get(
                    "development_host_key_fingerprint"
                ),
                "production_host_key_fingerprint": parameters.get(
                    "production_host_key_fingerprint"
                ),
                "service_configuration_revision": parameters.get("service_configuration_revision"),
            },
            strict=True,
        )

    @staticmethod
    def _hosting_service(row: Mapping[str, object]) -> HostingServiceContext:
        specification = row["specification"]
        if not isinstance(specification, Mapping):
            raise WorkerExecutionContextUnavailable("Hosting service configuration is invalid")
        health_check = specification.get("health_check")
        dependencies = specification.get("dependencies")
        environment = specification.get("environment")
        if (
            not isinstance(health_check, Mapping)
            or not isinstance(dependencies, list)
            or not isinstance(environment, list)
            or not all(isinstance(item, Mapping) for item in environment)
        ):
            raise WorkerExecutionContextUnavailable("Hosting service configuration is invalid")
        return HostingServiceContext.model_validate(
            {
                "service_id": row["service_id"],
                "source_repository_id": row["repository_id"],
                "configuration_revision": row["configuration_revision"],
                "specification": {
                    "service_name": specification.get("service_name"),
                    "dockerfile": specification.get("dockerfile"),
                    "build_context": specification.get("build_context"),
                    "port": specification.get("port"),
                    "health_check": {
                        "path": health_check.get("path"),
                        "timeout_seconds": health_check.get("timeout_seconds"),
                    },
                    "dependencies": tuple(dependencies),
                    "environment": tuple(
                        {
                            "name": item.get("name"),
                            "public_value": item.get("public_value"),
                            "secret_configured": item.get("secret_reference") is not None,
                        }
                        for item in environment
                    ),
                },
            },
            strict=True,
        )

    def _decrypt_server_key(self, row: Mapping[str, object]) -> str:
        key = self._settings.customer_server_credential_key
        key_id = self._settings.customer_server_credential_key_id
        if key is None or key_id is None or row["credential_key_id"] != key_id:
            raise WorkerExecutionContextUnavailable("Server credential key is unavailable")
        try:
            ciphertext = row["credential_ciphertext"]
            if not isinstance(ciphertext, bytes):
                raise WorkerExecutionContextUnavailable("Server credential is invalid")
            payload = json.loads(Fernet(key.get_secret_value().encode()).decrypt(ciphertext))
        except (InvalidToken, TypeError, ValueError) as error:
            raise WorkerExecutionContextUnavailable(
                "Server credential cannot be decrypted"
            ) from error
        if (
            not isinstance(payload, dict)
            or payload.get("server_id") != str(row["server_id"])
            or payload.get("organization_id") != str(row["organization_id"])
            or not isinstance(payload.get("private_key"), str)
        ):
            raise WorkerExecutionContextUnavailable("Server credential binding is invalid")
        return cast(str, payload["private_key"])

    def _decrypt_resource_credentials(self, row: Mapping[str, object]) -> dict[str, str]:
        key = self._settings.resource_key
        key_id = self._settings.resource_key_id
        if key is None or key_id is None or row.get("key_id") != key_id:
            raise WorkerExecutionContextUnavailable("Resource credential key is unavailable")
        try:
            ciphertext = row["ciphertext"]
            if not isinstance(ciphertext, bytes):
                raise WorkerExecutionContextUnavailable("Resource credentials are invalid")
            payload = json.loads(Fernet(key.get_secret_value().encode()).decrypt(ciphertext))
        except (InvalidToken, TypeError, ValueError) as error:
            raise WorkerExecutionContextUnavailable(
                "Resource credentials cannot be decrypted"
            ) from error
        credentials = payload.get("credentials") if isinstance(payload, dict) else None
        if (
            not isinstance(payload, dict)
            or payload.get("resource_id") != str(row["resource_id"])
            or not isinstance(credentials, dict)
            or any(
                not isinstance(credentials.get(name), str)
                for name in ("user", "database", "password", "administrator_password")
            )
        ):
            raise WorkerExecutionContextUnavailable("Resource credential binding is invalid")
        return credentials
