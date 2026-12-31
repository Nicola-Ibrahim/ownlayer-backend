"""Hub's authenticated, authorized command and query boundary."""

import asyncio
from collections.abc import AsyncGenerator, Mapping
from typing import Any
from uuid import UUID

from dishka import AsyncContainer, Scope

from backend_core.authorization.contracts import (
    AuthenticationRequired,
    AuthorizationDecisionPort,
    AuthorizationDenied,
    AuthorizationUnavailable,
    RequestCredentials,
    SessionCredentials,
)
from backend_core.authorization.enforcement import require_internal_authorized
from backend_core.db.unit_of_work import execute_in_action
from backend_core.mediator import (
    Command,
    HandlerRegistry,
    Mediator,
    Query,
    UnsupportedCommandOrQuery,
)
from backend_core.result import Result
from hub.application.delivery.deployments.complete_customer_workflow import (
    CompleteCustomerWorkflowDeploymentCommand,
)
from hub.application.delivery.deployments.complete_execution import (
    CompleteDeploymentExecutionCommand,
)
from hub.application.delivery.deployments.get_customer_workflow_context import (
    GetCustomerWorkflowDeploymentContextCommand,
)
from hub.application.delivery.deployments.get_runtime_context import (
    GetDeploymentRuntimeContextCommand,
)
from hub.application.delivery.deployments.schedule_ready_preview import (
    ScheduleReadyPreviewCommand,
)
from hub.application.delivery.image_builds.complete_execution import (
    CompleteImageBuildExecutionCommand,
)
from hub.application.delivery.image_builds.get_execution_context import (
    GetImageBuildExecutionContextCommand,
)
from hub.application.environments.delete_instance import (
    RequestEnvironmentCleanupCommand,
)
from hub.application.environments.expire_instances import (
    ExpireEnvironmentInstancesCommand,
)
from hub.application.environments.process_pull_request_closed import (
    ProcessPullRequestClosedCommand,
)
from hub.application.hosting.complete_execution import (
    CompleteHostingConfigurationPublicationCommand,
    CompleteHostingDeliveryConfigurationCommand,
    CompleteHostingDeliveryDisconnectionCommand,
)
from hub.application.hosting.complete_production_deployment import (
    CompleteProductionDeploymentCommand,
)
from hub.application.hosting.get_execution_context import (
    GetHostingConfigurationPublicationContextCommand,
    GetHostingDeliveryConfigurationContextCommand,
    GetHostingDisconnectionContextCommand,
)
from hub.application.infrastructure.servers.complete_server_configuration import (
    CompleteServerConfigurationCommand,
)
from hub.application.infrastructure.servers.complete_server_verification import (
    CompleteServerVerificationCommand,
)
from hub.application.infrastructure.servers.get_server_verification_context import (
    GetServerVerificationContextCommand,
)
from hub.application.infrastructure.terraform.complete_terraform_apply import (
    CompleteTerraformApplyCommand,
)
from hub.application.infrastructure.terraform.complete_terraform_plan import (
    CompleteTerraformPlanCommand,
)
from hub.application.infrastructure.worker_execution_context import (
    GetHostingServerCredentialContextCommand,
    GetServerConfigurationContextCommand,
    GetTerraformExecutionContextCommand,
)
from hub.application.interfaces.authorization import AuthorizationRepository
from hub.application.resources.complete_resource_operation import (
    CompleteResourceOperationCommand,
)
from hub.application.resources.expire_resource_leases import (
    ExpireResourceLeasesCommand,
    ExpireResourceLeasesResult,
)
from hub.application.resources.get_database_runtime_context import (
    GetDatabaseRuntimeContextCommand,
)
from hub.application.resources.get_resource_execution_context import (
    GetResourceExecutionContextCommand,
)
from hub.application.resources.get_resource_operation import OperationProgressReader
from hub.application.resources.request_reconciliation import (
    RequestResourceReconciliationCommand,
    RequestResourceReconciliationResult,
)
from hub.application.shared.errors import HubApplicationError, ledger_unavailable
from hub.application.source_control.complete_external_operation import (
    CompletePrivateRepositoryCreationCommand,
    CompleteSourceImportCommand,
)
from hub.application.source_control.complete_source_preparation import (
    CompleteSourcePreparationCommand,
)
from hub.application.source_control.get_execution_context import (
    GetPrivateRepositoryCreationContextCommand,
    GetSourceImportContextCommand,
    GetSourcePreparationContextCommand,
    ReviewSourceImportFilesCommand,
)
from hub.application.source_control.get_github_execution_context import (
    GetGitHubDeploymentExecutionContextCommand,
    GetGitHubRepositoryExecutionContextCommand,
)
from hub.application.source_control.get_preview_cleanup_context import (
    GetPreviewCleanupCandidatesCommand,
    GetPullRequestPreviewCleanupCandidatesCommand,
)
from hub.authorization import authorize_operation
from hub.contracts import (
    GitHubWebhookProcessor,
)
from hub.contracts import HubFacade as HubFacadeContract
from hub.delivery_execution_contracts import DeliveryExecution
from hub.domain.errors import DomainError
from hub.environment_execution_contracts import (
    EnvironmentCleanupRequested,
    EnvironmentExecution,
    ExpireEnvironmentInstancesResult,
)
from hub.hosting_execution_contracts import HostingExecution
from hub.resource_execution_contracts import ResourceExecution
from hub.server_verification_contracts import (
    ServerVerificationContext,
    ServerVerificationExecution,
)
from hub.source_control_execution_contracts import SourceControlExecution
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityAuthenticationRejected,
    IdentityServiceUnavailable,
    IdentitySessionAuthority,
)
from identity.contracts import IdentityFacade as IdentityFacadeContract
from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentContextRequest,
    CustomerWorkflowDeploymentResultMessage,
    DeploymentExecutionResultMessage,
    DeploymentRuntimeContext,
    DeploymentRuntimeContextRequest,
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
    ImageBuildExecutionResultMessage,
    PreviewDeploymentScheduleRequest,
    PreviewDeploymentScheduleResult,
    ProductionDeploymentCompletedResultMessage,
)
from ownlayer_contracts.github_access import (
    GitHubDeploymentExecutionContext,
    GitHubDeploymentExecutionRequest,
    GitHubRepositoryExecutionContext,
    GitHubRepositoryExecutionRequest,
)
from ownlayer_contracts.hosting import (
    HostingConfigurationPublicationExecutionContext,
    HostingConfigurationPublicationResultMessage,
    HostingDeliveryConfigurationExecutionContext,
    HostingDisconnectionExecutionContext,
    HostingExecutionContextRequest,
    HostingExecutionResultMessage,
)
from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
    ServerConfigurationContext,
    ServerConfigurationContextRequest,
    ServerConfigurationResultMessage,
    ServerVerificationResultMessage,
    TerraformExecutionContext,
    TerraformExecutionContextRequest,
    TerraformExecutionResultMessage,
)
from ownlayer_contracts.preview_cleanup import (
    PreviewCleanupCandidates,
    PreviewCleanupCandidatesRequest,
    PullRequestPreviewCleanupCandidates,
    PullRequestPreviewCleanupRequest,
)
from ownlayer_contracts.resources import (
    DatabaseRuntimeContext,
    DatabaseRuntimeContextRequest,
    ResourceExecutionContext,
    ResourceExecutionContextRequest,
    ResourceExecutionResultMessage,
    ResourceReconciliationRequest,
)
from ownlayer_contracts.source_control import (
    PrivateRepositoryCreationExecutionContext,
    PrivateRepositoryCreationResultMessage,
    SourceImportExecutionContext,
    SourceImportResultMessage,
    SourceImportReviewRequest,
    SourceImportReviewResult,
    SourcePreparationExecutionContext,
    SourcePreparationExecutionRequest,
    SourcePreparationResultMessage,
)
from shared.db.errors import DatabaseFailure, DatabaseUnavailable

_HUB_OPERATION_TIMEOUT_SECONDS = 60
_EXPECTED_ERRORS = (
    HubApplicationError,
    DomainError,
    AuthenticationRequired,
    AuthorizationDenied,
    AuthorizationUnavailable,
    IdentityServiceUnavailable,
    DatabaseFailure,
    UnsupportedCommandOrQuery,
)


class HubFacade(
    HubFacadeContract,
    EnvironmentExecution,
    GitHubWebhookProcessor,
    ServerVerificationExecution,
    ResourceExecution,
    SourceControlExecution,
    HostingExecution,
    DeliveryExecution,
):
    def __init__(
        self,
        container: AsyncContainer,
        identity: IdentityFacadeContract,
        credentials: RequestCredentials,
        registry: HandlerRegistry,
    ) -> None:
        self._container = container
        self._identity = identity
        self._credentials = credentials
        self._registry = registry

    async def execute[ResultT](self, command: Command[ResultT]) -> Result[ResultT]:
        return await self._execute(command)

    async def get_server_verification_context(
        self, *, operation_id: UUID, generation: int, expected_server_version: int
    ) -> Result[ServerVerificationContext]:
        command = GetServerVerificationContextCommand(
            operation_id=operation_id,
            generation=generation,
            expected_server_version=expected_server_version,
        )
        return await self._execute(command, trusted_internal=True)

    async def get_resource_execution_context(
        self, request: ResourceExecutionContextRequest
    ) -> Result[ResourceExecutionContext]:
        return await self._execute(
            GetResourceExecutionContextCommand(request=request), trusted_internal=True
        )

    async def get_database_runtime_context(
        self, request: DatabaseRuntimeContextRequest
    ) -> Result[DatabaseRuntimeContext]:
        return await self._execute(
            GetDatabaseRuntimeContextCommand(request=request), trusted_internal=True
        )

    async def expire_resource_leases(self) -> Result[ExpireResourceLeasesResult]:
        return await self._execute(ExpireResourceLeasesCommand(), trusted_internal=True)

    async def request_resource_reconciliation(
        self, request: ResourceReconciliationRequest
    ) -> Result[RequestResourceReconciliationResult]:
        return await self._execute(
            RequestResourceReconciliationCommand(request=request), trusted_internal=True
        )

    async def apply_resource_execution_result(
        self, message: ResourceExecutionResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteResourceOperationCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def request_environment_cleanup(
        self, *, project_id: UUID, instance_id: UUID
    ) -> Result[EnvironmentCleanupRequested]:
        return await self._execute(
            RequestEnvironmentCleanupCommand(project_id=project_id, instance_id=instance_id),
            trusted_internal=True,
        )

    async def expire_environment_instances(
        self, *, limit: int = 100
    ) -> Result[ExpireEnvironmentInstancesResult]:
        return await self._execute(
            ExpireEnvironmentInstancesCommand(limit=limit), trusted_internal=True
        )

    async def apply_server_verification_result(
        self, message: ServerVerificationResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteServerVerificationCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def get_server_configuration_context(
        self, request: ServerConfigurationContextRequest
    ) -> Result[ServerConfigurationContext]:
        return await self._execute(
            GetServerConfigurationContextCommand(request=request), trusted_internal=True
        )

    async def get_hosting_server_credential_context(
        self, request: HostingServerCredentialContextRequest
    ) -> Result[HostingServerCredentialContext]:
        return await self._execute(
            GetHostingServerCredentialContextCommand(request=request), trusted_internal=True
        )

    async def get_terraform_execution_context(
        self, request: TerraformExecutionContextRequest
    ) -> Result[TerraformExecutionContext]:
        return await self._execute(
            GetTerraformExecutionContextCommand(request=request), trusted_internal=True
        )

    async def apply_server_configuration_result(
        self, message: ServerConfigurationResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteServerConfigurationCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def apply_terraform_execution_result(
        self, message: TerraformExecutionResultMessage
    ) -> Result[None]:
        handler_command = (
            CompleteTerraformPlanCommand(message=message)
            if message.stage == "plan"
            else CompleteTerraformApplyCommand(message=message)
        )
        result = await self._execute(handler_command, trusted_internal=True)
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def apply_private_repository_creation_result(
        self, message: PrivateRepositoryCreationResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompletePrivateRepositoryCreationCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def get_private_repository_creation_context(
        self, creation_id: UUID
    ) -> Result[PrivateRepositoryCreationExecutionContext]:
        return await self._execute(
            GetPrivateRepositoryCreationContextCommand(creation_id=creation_id),
            trusted_internal=True,
        )

    async def get_github_repository_execution_context(
        self, request: GitHubRepositoryExecutionRequest
    ) -> Result[GitHubRepositoryExecutionContext]:
        return await self._execute(
            GetGitHubRepositoryExecutionContextCommand(request=request), trusted_internal=True
        )

    async def get_preview_cleanup_candidates(
        self, request: PreviewCleanupCandidatesRequest
    ) -> Result[PreviewCleanupCandidates]:
        return await self._execute(
            GetPreviewCleanupCandidatesCommand(request=request), trusted_internal=True
        )

    async def get_pull_request_preview_cleanup_candidates(
        self, request: PullRequestPreviewCleanupRequest
    ) -> Result[PullRequestPreviewCleanupCandidates]:
        return await self._execute(
            GetPullRequestPreviewCleanupCandidatesCommand(request=request),
            trusted_internal=True,
        )

    async def get_github_deployment_execution_context(
        self, request: GitHubDeploymentExecutionRequest
    ) -> Result[GitHubDeploymentExecutionContext]:
        return await self._execute(
            GetGitHubDeploymentExecutionContextCommand(request=request), trusted_internal=True
        )

    async def get_source_import_context(
        self, import_id: UUID
    ) -> Result[SourceImportExecutionContext]:
        return await self._execute(
            GetSourceImportContextCommand(import_id=import_id), trusted_internal=True
        )

    async def review_source_import_files(
        self, request: SourceImportReviewRequest
    ) -> Result[SourceImportReviewResult]:
        return await self._execute(
            ReviewSourceImportFilesCommand(request=request), trusted_internal=True
        )

    async def get_source_preparation_context(
        self, request: SourcePreparationExecutionRequest
    ) -> Result[SourcePreparationExecutionContext]:
        return await self._execute(
            GetSourcePreparationContextCommand(request=request), trusted_internal=True
        )

    async def apply_source_import_result(self, message: SourceImportResultMessage) -> Result[None]:
        result = await self._execute(
            CompleteSourceImportCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def apply_source_preparation_result(
        self, message: SourcePreparationResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteSourcePreparationCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def apply_hosting_configuration_publication_result(
        self, message: HostingConfigurationPublicationResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteHostingConfigurationPublicationCommand(message=message),
            trusted_internal=True,
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def get_hosting_configuration_publication_context(
        self, request: HostingExecutionContextRequest
    ) -> Result[HostingConfigurationPublicationExecutionContext]:
        return await self._execute(
            GetHostingConfigurationPublicationContextCommand(request=request),
            trusted_internal=True,
        )

    async def get_hosting_delivery_configuration_context(
        self, request: HostingExecutionContextRequest
    ) -> Result[HostingDeliveryConfigurationExecutionContext]:
        return await self._execute(
            GetHostingDeliveryConfigurationContextCommand(request=request),
            trusted_internal=True,
        )

    async def get_hosting_disconnection_context(
        self, request: HostingExecutionContextRequest
    ) -> Result[HostingDisconnectionExecutionContext]:
        return await self._execute(
            GetHostingDisconnectionContextCommand(request=request), trusted_internal=True
        )

    async def apply_hosting_delivery_configuration_result(
        self, message: HostingExecutionResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteHostingDeliveryConfigurationCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def apply_hosting_delivery_disconnection_result(
        self, message: HostingExecutionResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteHostingDeliveryDisconnectionCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def apply_production_deployment_completed_result(
        self, message: ProductionDeploymentCompletedResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteProductionDeploymentCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def get_image_build_execution_context(
        self, request: ImageBuildExecutionContextRequest
    ) -> Result[ImageBuildExecutionContext]:
        return await self._execute(
            GetImageBuildExecutionContextCommand(request=request), trusted_internal=True
        )

    async def get_deployment_runtime_context(
        self, request: DeploymentRuntimeContextRequest
    ) -> Result[DeploymentRuntimeContext]:
        return await self._execute(
            GetDeploymentRuntimeContextCommand(request=request), trusted_internal=True
        )

    async def get_customer_workflow_deployment_context(
        self, request: CustomerWorkflowDeploymentContextRequest
    ) -> Result[CustomerWorkflowDeploymentContext]:
        return await self._execute(
            GetCustomerWorkflowDeploymentContextCommand(request=request), trusted_internal=True
        )

    async def schedule_preview_deployment(
        self, request: PreviewDeploymentScheduleRequest
    ) -> Result[PreviewDeploymentScheduleResult]:
        return await self._execute(
            ScheduleReadyPreviewCommand(request=request), trusted_internal=True
        )

    async def apply_image_build_execution_result(
        self, message: ImageBuildExecutionResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteImageBuildExecutionCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def apply_deployment_execution_result(
        self, message: DeploymentExecutionResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteDeploymentExecutionCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def apply_customer_workflow_deployment_result(
        self, message: CustomerWorkflowDeploymentResultMessage
    ) -> Result[None]:
        result = await self._execute(
            CompleteCustomerWorkflowDeploymentCommand(message=message), trusted_internal=True
        )
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def query[ResultT](self, query: Query[ResultT]) -> Result[ResultT]:
        return await self._execute(query)

    async def stream_operation_progress(
        self, project_id: UUID, operation_id: UUID
    ) -> AsyncGenerator[Result[Any]]:
        reader = await self._container.get(OperationProgressReader)
        async for result in reader.updates(project_id, operation_id):
            if result.is_fail:
                yield Result.fail(result.failure.error, details=result.failure.details)
                return
            yield Result.ok(result.value)

    async def process_closed_pull_request(
        self,
        *,
        provider_repository_id: str,
        pull_request_number: int,
        delivery_id: UUID,
    ) -> Result[None]:
        command = ProcessPullRequestClosedCommand(
            provider_repository_id=provider_repository_id,
            pull_request_number=pull_request_number,
            delivery_id=delivery_id,
        )
        result = await self._execute(command, trusted_internal=True)
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def _execute[ResultT](
        self,
        operation: Command[ResultT] | Query[ResultT],
        *,
        trusted_internal: bool = False,
    ) -> Result[ResultT]:
        try:
            async with asyncio.timeout(_HUB_OPERATION_TIMEOUT_SECONDS):
                return await self._execute_operation(
                    operation,
                    trusted_internal=trusted_internal,
                )
        except TimeoutError as error:
            timeout_error = HubApplicationError(
                "operation_timed_out",
                "The operation exceeded its total execution time limit",
                kind="unavailable",
            )
            timeout_error.__cause__ = error
            return Result.fail(timeout_error)

    async def _execute_operation[ResultT](
        self,
        operation: Command[ResultT] | Query[ResultT],
        *,
        trusted_internal: bool,
    ) -> Result[ResultT]:
        try:
            registration = self._registry.registration_for(operation)
            mode = operation.authorization.mode
            context: Mapping[type[object], object] | None
            if trusted_internal:
                if mode != "internal" or not isinstance(operation, Command):
                    raise AuthorizationDenied()
                principal = None
                context = None
            else:
                if mode != "protected":
                    raise AuthorizationDenied()
                principal = await self._resolve_principal(self._session_credentials())
                context = {AuthenticatedPrincipal: principal}

            if registration.external_io:
                authorized = await execute_in_action(
                    self._container,
                    lambda action: self._authorize(
                        action, operation, principal=principal, trusted_internal=trusted_internal
                    ),
                    context,
                )
                async with self._container(
                    scope=Scope.ACTION,
                    context=None if context is None else dict(context),
                ) as action:
                    value = await self._mediate(action, authorized)
            else:

                async def execute_action(action: AsyncContainer) -> ResultT:
                    authorized = await self._authorize(
                        action, operation, principal=principal, trusted_internal=trusted_internal
                    )
                    return await self._mediate(action, authorized)

                value = await execute_in_action(self._container, execute_action, context)
            return Result.ok(value)
        except DatabaseUnavailable as error:
            unavailable = ledger_unavailable()
            unavailable.__cause__ = error
            return Result.fail(unavailable)
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def _authorize[ResultT](
        self,
        action: AsyncContainer,
        operation: Command[ResultT] | Query[ResultT],
        *,
        principal: AuthenticatedPrincipal | None,
        trusted_internal: bool,
    ) -> Command[ResultT] | Query[ResultT]:
        if trusted_internal:
            authorizer = await action.get(AuthorizationDecisionPort)
            await require_internal_authorized(
                authorizer,
                operation,
                AuthorizationDenied(message="The token does not permit this action"),
            )
        elif principal is None:
            raise AuthorizationDenied()
        else:
            credentials = self._session_credentials()
            authority = await action.get(IdentitySessionAuthority)
            try:
                await authority.authenticate(
                    principal,
                    credentials.session_token or "",
                    csrf_required=credentials.csrf_required,
                    csrf_token=credentials.csrf_token,
                    lock_for_mutation=credentials.lock_session,
                )
            except IdentityAuthenticationRejected as error:
                raise AuthenticationRequired() from error

            repository = await action.get(AuthorizationRepository)
            authorizer = await action.get(AuthorizationDecisionPort)
            facts = await repository.read(subject_id=principal.user_id, operation=operation)
            return await authorize_operation(operation, facts, authorizer)
        return operation

    async def _mediate[ResultT](
        self,
        action: AsyncContainer,
        operation: Command[ResultT] | Query[ResultT],
    ) -> ResultT:
        return await Mediator(self._registry, action.get).execute(operation)

    async def _resolve_principal(self, credentials: SessionCredentials) -> AuthenticatedPrincipal:
        if credentials.session_token is None:
            raise AuthenticationRequired()
        result = await self._identity.resolve_principal(credentials.session_token)
        if result.is_ok:
            return result.value
        error = result.failure.error
        if isinstance(error, IdentityServiceUnavailable):
            raise error
        if isinstance(error, DatabaseUnavailable):
            raise IdentityServiceUnavailable() from error
        if isinstance(error, DatabaseFailure):
            raise error
        raise AuthenticationRequired() from error

    def _session_credentials(self) -> SessionCredentials:
        if not isinstance(self._credentials.identity, SessionCredentials):
            raise AuthenticationRequired()
        return self._credentials.identity
