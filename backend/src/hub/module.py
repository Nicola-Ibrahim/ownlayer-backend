"""Hub bounded-context Dishka module."""

from collections.abc import AsyncIterator
from uuid import UUID

from dishka import AsyncContainer, Provider, Scope, alias, provide
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend_core.authorization.contracts import RequestCredentials
from backend_core.mediator import HandlerRegistry
from backend_settings import BackendSettings
from hub.application.environments.request_preview_environment import PreviewEnvironmentAcceptance
from hub.application.interfaces.authorization import AuthorizationRepository
from hub.application.interfaces.delivery import (
    ApplicationDeploymentRepository,
    ImageBuildRepository,
)
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.infrastructure import (
    AwsConnectionVerifier,
    AwsCustomerConnectionRepository,
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerCredentialCipher,
    ServerVerificationRepository,
    SshDeploymentKeyGenerator,
    TerraformRunRepository,
    TerraformStackRepository,
)
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectMembershipRepository, ProjectRepository
from hub.application.interfaces.provisioning import DatabaseCredentialGenerator
from hub.application.interfaces.resources import ResourceRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    GitHubAuthorizationAttemptStore,
    GitHubAuthorizationPersistence,
    GitHubAuthorizationProvider,
    GitHubAuthorizationSettings,
    GitHubDeploymentReader,
    GitHubRepositoryProvider,
    GitHubRepositoryReader,
    GitHubSourceProvider,
    GitHubWorkflowReader,
    PrivateRepositoryCreationRepository,
    SourceArchiveInspector,
    SourceControlConnectionRepository,
    SourceControlQueries,
    SourceImportRepository,
)
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.resources.get_resource_operation import OperationProgressReader
from hub.application.resources.request_resource_provisioning import ResourceRequestOperation
from hub.contracts import GitHubWebhookProcessor
from hub.contracts import HubFacade as HubFacadeContract
from hub.delivery_execution_contracts import DeliveryExecution
from hub.domain.delivery.image_build import ImageBuildRetryPolicy
from hub.domain.resources.capacity import ProjectQuotaConfiguration
from hub.environment_execution_contracts import EnvironmentExecution
from hub.hosting_execution_contracts import HostingExecution
from hub.infra.facade import HubFacade
from hub.infra.github.authorization import GitHubAuthorization
from hub.infra.github.client import GitHubClient
from hub.infra.github.deployments import GitHubDeployments
from hub.infra.github.pull_requests import GitHubPullRequests
from hub.infra.github.repositories import GitHubRepositories
from hub.infra.github.source import GitHubSource
from hub.infra.github.workflows import GitHubWorkflows
from hub.infra.infrastructure.aws_connection import AwsCustomerAccountVerifier
from hub.infra.operation_progress import CurrentOperationProgressReader
from hub.infra.persistence.authorization import SQLAlchemyAuthorizationRepository
from hub.infra.persistence.delivery.application_deployments import (
    SQLAlchemyApplicationDeploymentRepository,
)
from hub.infra.persistence.delivery.image_builds import SQLAlchemyImageBuildRepository
from hub.infra.persistence.environments.repository import SQLAlchemyEnvironmentInstanceRepository
from hub.infra.persistence.infrastructure.aws import (
    SQLAlchemyAwsCustomerConnectionRepository,
)
from hub.infra.persistence.infrastructure.servers import (
    SQLAlchemyCustomerVpsRepository,
    SQLAlchemyServerConfigurationRepository,
    SQLAlchemyServerVerificationRepository,
)
from hub.infra.persistence.infrastructure.terraform import (
    SQLAlchemyTerraformRunRepository,
    SQLAlchemyTerraformStackRepository,
)
from hub.infra.persistence.onboarding.repository import SQLAlchemyProjectOnboardingRepository
from hub.infra.persistence.organizations.repository import SQLAlchemyOrganizationRepository
from hub.infra.persistence.projects.memberships import SQLAlchemyProjectMembershipRepository
from hub.infra.persistence.projects.repository import SQLAlchemyProjectRepository
from hub.infra.persistence.resources.repository import SQLAlchemyResourceRepository
from hub.infra.persistence.services.repository import SQLAlchemyServiceRepository
from hub.infra.persistence.source_control.connections import (
    SQLAlchemyGitHubAuthorizationAttemptStore,
    SQLAlchemyGitHubAuthorizationPersistence,
    SQLAlchemySourceControlConnectionRepository,
    SQLAlchemySourceControlQueries,
)
from hub.infra.persistence.source_control.imports import (
    SQLAlchemyPrivateRepositoryCreationRepository,
    SQLAlchemySourceImportRepository,
)
from hub.infra.persistence.source_control.preparation import (
    SQLAlchemySourcePreparationRepository,
)
from hub.infra.persistence.source_control.repositories import (
    SQLAlchemyConnectedRepositoryStore,
)
from hub.infra.resource_catalog import create_approved_resource_catalog
from hub.infra.security.credentials import SecureDatabaseCredentialGenerator
from hub.infra.security.server_credentials import (
    Ed25519DeploymentKeyGenerator,
    FernetServerCredentialCipher,
)
from hub.infra.source_control.archive import ZipSourceArchiveInspector
from hub.resource_execution_contracts import ResourceExecution
from hub.server_verification_contracts import ServerVerificationExecution
from hub.source_control_execution_contracts import SourceControlExecution
from identity.contracts import IdentityFacade as IdentityFacadeContract
from shared.outbox.writer import SQLAlchemyOutboxWriter


class HubModule(Provider):
    """Register Hub handlers, provider clients, and scoped repositories."""

    facade_contract = alias(HubFacade, provides=HubFacadeContract)
    environment_execution = alias(HubFacade, provides=EnvironmentExecution)
    webhook_processor = alias(HubFacade, provides=GitHubWebhookProcessor)
    server_verification_execution = alias(HubFacade, provides=ServerVerificationExecution)
    resource_execution = alias(HubFacade, provides=ResourceExecution)
    source_control_execution = alias(HubFacade, provides=SourceControlExecution)
    hosting_execution = alias(HubFacade, provides=HostingExecution)
    delivery_execution = alias(HubFacade, provides=DeliveryExecution)

    database_credential_generator = provide(
        SecureDatabaseCredentialGenerator,
        provides=DatabaseCredentialGenerator,
        scope=Scope.APP,
    )

    @provide(scope=Scope.REQUEST)
    def facade(
        self,
        container: AsyncContainer,
        identity: IdentityFacadeContract,
        credentials: RequestCredentials,
    ) -> HubFacade:
        return HubFacade(container, identity, credentials, self._registry)

    authorization_repository = provide(
        SQLAlchemyAuthorizationRepository,
        provides=AuthorizationRepository,
        scope=Scope.ACTION,
    )

    operation_progress_reader = provide(
        CurrentOperationProgressReader,
        provides=OperationProgressReader,
        scope=Scope.REQUEST,
    )

    @provide(scope=Scope.REQUEST)
    def github_authorization_persistence(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> GitHubAuthorizationPersistence:
        return SQLAlchemyGitHubAuthorizationPersistence(sessions)

    def __init__(self, registry: HandlerRegistry) -> None:
        super().__init__(scope=Scope.ACTION)
        self._registry = registry
        for handler in dict.fromkeys(item.handler_type for item in registry.handlers.values()):
            self.provide(handler, provides=handler)

    @provide(scope=Scope.APP)
    def installation_id(self, settings: BackendSettings) -> UUID | None:
        return settings.installation_id

    @provide(scope=Scope.APP)
    def build_target_id(self, settings: BackendSettings) -> str:
        return settings.build_target_id

    @provide(scope=Scope.APP)
    def build_retry_policy(self) -> ImageBuildRetryPolicy:
        return ImageBuildRetryPolicy()

    @provide(scope=Scope.APP)
    def project_quota_policy(self) -> ProjectQuotaConfiguration:
        return ProjectQuotaConfiguration()

    @provide(scope=Scope.APP, provides=ServerCredentialCipher | None)
    def server_credential_cipher(self, settings: BackendSettings) -> ServerCredentialCipher | None:
        if (
            not settings.customer_server_execution_enabled
            or settings.customer_server_credential_key is None
            or settings.customer_server_credential_key_id is None
        ):
            return None
        return FernetServerCredentialCipher(
            settings.customer_server_credential_key.get_secret_value(),
            settings.customer_server_credential_key_id,
        )

    @provide(scope=Scope.APP)
    def server_verification_execution_enabled(self, settings: BackendSettings) -> bool:
        return settings.server_verification_execution_enabled

    server_deployment_key_generator = provide(
        Ed25519DeploymentKeyGenerator,
        provides=SshDeploymentKeyGenerator,
        scope=Scope.APP,
    )

    @provide(scope=Scope.APP, provides=AwsConnectionVerifier)
    def aws_connection_verifier(self, settings: BackendSettings) -> AwsConnectionVerifier:
        access_key_id = settings.aws_connection_access_key_id
        secret_access_key = settings.aws_connection_secret_access_key
        credentials = None
        if access_key_id is not None and secret_access_key is not None:
            credentials = {
                "aws_access_key_id": access_key_id.get_secret_value(),
                "aws_secret_access_key": secret_access_key.get_secret_value(),
            }
            if settings.aws_connection_session_token is not None:
                credentials["aws_session_token"] = (
                    settings.aws_connection_session_token.get_secret_value()
                )
        return AwsCustomerAccountVerifier(base_credentials=credentials)

    @provide(scope=Scope.APP)
    def approved_catalog(self, settings: BackendSettings) -> ApprovedResourceCatalog:
        return create_approved_resource_catalog(settings)

    @provide(scope=Scope.APP)
    async def github_client(self, settings: BackendSettings) -> AsyncIterator[GitHubClient]:
        client = GitHubClient(
            settings.github_api_url,
            app_id=settings.github_app_id,
            app_private_key=(
                settings.github_app_private_key.get_secret_value()
                if settings.github_app_private_key is not None
                else None
            ),
            oauth_client_id=settings.github_client_id,
            oauth_client_secret=(
                settings.github_client_secret.get_secret_value()
                if settings.github_client_secret is not None
                else None
            ),
            oauth_callback_url=settings.github_callback_url,
        )
        try:
            yield client
        finally:
            await client.aclose()

    github_authorization = provide(
        GitHubAuthorization, provides=GitHubAuthorizationProvider, scope=Scope.APP
    )

    github_repositories = provide(
        GitHubRepositories,
        provides=GitHubRepositoryProvider,
        scope=Scope.APP,
    )

    github_source = provide(GitHubSource, provides=GitHubSourceProvider, scope=Scope.APP)
    github_repository_reader = provide(
        GitHubPullRequests, provides=GitHubRepositoryReader, scope=Scope.APP
    )
    github_workflow_reader = provide(
        GitHubWorkflows, provides=GitHubWorkflowReader, scope=Scope.APP
    )
    github_deployment_reader = provide(
        GitHubDeployments, provides=GitHubDeploymentReader, scope=Scope.APP
    )

    github_authorization_settings = alias(
        BackendSettings,
        provides=GitHubAuthorizationSettings,
    )

    source_archive_inspector = provide(
        ZipSourceArchiveInspector,
        provides=SourceArchiveInspector,
        scope=Scope.APP,
    )

    source_control_connection_repository = provide(
        SQLAlchemySourceControlConnectionRepository,
        provides=SourceControlConnectionRepository,
        scope=Scope.ACTION,
    )
    connected_repository_store = provide(
        SQLAlchemyConnectedRepositoryStore,
        provides=ConnectedRepositoryStore,
        scope=Scope.ACTION,
    )
    private_repository_creation_repository = provide(
        SQLAlchemyPrivateRepositoryCreationRepository,
        provides=PrivateRepositoryCreationRepository,
        scope=Scope.ACTION,
    )
    source_import_repository = provide(
        SQLAlchemySourceImportRepository,
        provides=SourceImportRepository,
        scope=Scope.ACTION,
    )
    github_authorization_attempt_repository = provide(
        SQLAlchemyGitHubAuthorizationAttemptStore,
        provides=GitHubAuthorizationAttemptStore,
        scope=Scope.ACTION,
    )
    source_control_query_repository = provide(
        SQLAlchemySourceControlQueries,
        provides=SourceControlQueries,
        scope=Scope.ACTION,
    )
    source_preparation_repository = provide(
        SQLAlchemySourcePreparationRepository,
        provides=SourcePreparationRepository,
        scope=Scope.ACTION,
    )
    transactional_outbox = provide(
        SQLAlchemyOutboxWriter,
        provides=TransactionalOutbox,
        scope=Scope.ACTION,
    )

    build_repository = provide(
        SQLAlchemyImageBuildRepository,
        provides=ImageBuildRepository,
        scope=Scope.ACTION,
    )

    deployment_repository = provide(
        SQLAlchemyApplicationDeploymentRepository,
        provides=ApplicationDeploymentRepository,
        scope=Scope.ACTION,
    )

    environment_instance_repository = provide(
        SQLAlchemyEnvironmentInstanceRepository,
        provides=EnvironmentInstanceRepository,
        scope=Scope.ACTION,
    )

    service_repository = provide(
        SQLAlchemyServiceRepository,
        provides=ServiceRepository,
        scope=Scope.ACTION,
    )
    project_repository = provide(
        SQLAlchemyProjectRepository,
        provides=ProjectRepository,
        scope=Scope.ACTION,
    )

    organization_repository = provide(
        SQLAlchemyOrganizationRepository,
        provides=OrganizationRepository,
        scope=Scope.ACTION,
    )

    project_membership_repository = provide(
        SQLAlchemyProjectMembershipRepository,
        provides=ProjectMembershipRepository,
        scope=Scope.ACTION,
    )

    onboarding_repository = provide(
        SQLAlchemyProjectOnboardingRepository,
        provides=ProjectOnboardingRepository,
        scope=Scope.ACTION,
    )
    customer_vps_repository = provide(
        SQLAlchemyCustomerVpsRepository,
        provides=CustomerVpsRepository,
        scope=Scope.ACTION,
    )
    server_verification_repository = provide(
        SQLAlchemyServerVerificationRepository,
        provides=ServerVerificationRepository,
        scope=Scope.ACTION,
    )
    server_configuration_repository = provide(
        SQLAlchemyServerConfigurationRepository,
        provides=ServerConfigurationRepository,
        scope=Scope.ACTION,
    )
    aws_customer_connection_repository = provide(
        SQLAlchemyAwsCustomerConnectionRepository,
        provides=AwsCustomerConnectionRepository,
        scope=Scope.ACTION,
    )
    terraform_stack_repository = provide(
        SQLAlchemyTerraformStackRepository,
        provides=TerraformStackRepository,
        scope=Scope.ACTION,
    )
    terraform_run_repository = provide(
        SQLAlchemyTerraformRunRepository,
        provides=TerraformRunRepository,
        scope=Scope.ACTION,
    )
    resource_repository = provide(
        SQLAlchemyResourceRepository,
        provides=ResourceRepository,
        scope=Scope.ACTION,
    )
    resource_request_operation = provide(ResourceRequestOperation, scope=Scope.ACTION)
    preview_environment_acceptance = provide(PreviewEnvironmentAcceptance, scope=Scope.ACTION)
