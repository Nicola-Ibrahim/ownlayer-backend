"""Hub bounded-context Dishka module."""

from uuid import UUID

from dishka import AsyncContainer, Provider, Scope, alias, provide

from backend_settings import BackendSettings
from hub.application.environments.request_preview_environment import PreviewEnvironmentAcceptance
from hub.application.interfaces.delivery import (
    BuildLogReader,
    BuildRepository,
    DeploymentLogReader,
    DeploymentReader,
    DeploymentRepository,
)
from hub.application.interfaces.environments import (
    EnvironmentInstanceReader,
    EnvironmentInstanceRepository,
    PreviewEnvironmentAcceptanceAccess,
)
from hub.application.interfaces.infrastructure import (
    AwsConnectionVerifier,
    AwsCustomerConnectionAccess,
    AwsCustomerConnectionRepository,
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerCredentialCipher,
    ServerVerificationRepository,
    SshDeploymentKeyGenerator,
    TerraformRunRepository,
    TerraformStackRepository,
    VpsVerificationProvider,
)
from hub.application.interfaces.onboarding import (
    HostingAccess,
    HostingConfigurationRenderer,
    ProjectOnboardingRepository,
)
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectMembershipRepository, ProjectRepository
from hub.application.interfaces.resources import ResourceRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubAuthorizationAccess,
    GitHubAuthorizationAttemptStore,
    GitHubAuthorizationProvider,
    GitHubAuthorizationSettings,
    GitHubConfigurationProvider,
    GitHubCustomerWorkflowProvider,
    GitHubDeploymentEnvironmentProvider,
    GitHubDeploymentReader,
    GitHubRepositoryAccess,
    GitHubRepositoryProvider,
    GitHubRepositoryReader,
    GitHubSourceProvider,
    GitHubWorkflowExecutor,
    GitHubWorkflowReader,
    SourceArchiveInspector,
    SourceControlConnectionRepository,
    SourceControlQueries,
)
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.organizations.list_my_organization_invitations import (
    OrganizationInvitationReader,
)
from hub.application.organizations.list_organization_members import OrganizationMembersReader
from hub.application.organizations.list_organizations import OrganizationListReader
from hub.application.projects.get_project import GetProjectReader
from hub.application.projects.list_project_members import ListProjectMembersReader
from hub.application.projects.list_projects import ListProjectsReader
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.resources.get_resource_operation import OperationProgressReader
from hub.application.resources.reader import ResourceReader
from hub.application.resources.request_resource import ResourceRequestOperation
from hub.contracts import GitHubWebhookProcessor
from hub.contracts import HubFacade as HubFacadeContract
from hub.domain.delivery.build import BuildRetryPolicy
from hub.domain.resources.capacity import ProjectQuotaConfiguration
from hub.infra.facade import HubFacade
from hub.infra.hosting.access import ActionHostingAccess
from hub.infra.hosting.renderer import FastApiVpsHostingConfigurationRenderer
from hub.infra.infrastructure.aws_connection import AwsCustomerAccountVerifier
from hub.infra.infrastructure.aws_connection_access import ActionAwsCustomerConnectionAccess
from hub.infra.infrastructure.openssh import OpenSshVpsVerifier
from hub.infra.operation_progress import CurrentOperationProgressReader
from hub.infra.persistence.authorization_facts import (
    AuthorizationFactsReader,
    SQLAlchemyAuthorizationFactsReader,
)
from hub.infra.persistence.execution.preview_environment_acceptance import (
    ActionPreviewEnvironmentAcceptance,
)
from hub.infra.persistence.outbox import (
    SQLAlchemyTransactionalOutbox,
)
from hub.infra.persistence.repositories.builds import SQLAlchemyBuildRepository
from hub.infra.persistence.repositories.connected_repository import (
    SQLAlchemyConnectedRepositoryRepository,
)
from hub.infra.persistence.repositories.deployments import SQLAlchemyDeploymentRepository
from hub.infra.persistence.repositories.environments import SQLAlchemyEnvironmentInstanceRepository
from hub.infra.persistence.repositories.infrastructure.aws_connection import (
    SQLAlchemyAwsCustomerConnectionRepository,
)
from hub.infra.persistence.repositories.infrastructure.servers import (
    SQLAlchemyCustomerVpsRepository,
    SQLAlchemyServerConfigurationRepository,
    SQLAlchemyServerVerificationRepository,
)
from hub.infra.persistence.repositories.infrastructure.terraform import (
    SQLAlchemyTerraformRunRepository,
    SQLAlchemyTerraformStackRepository,
)
from hub.infra.persistence.repositories.memberships import SQLAlchemyProjectMembershipRepository
from hub.infra.persistence.repositories.onboarding import SQLAlchemyProjectOnboardingRepository
from hub.infra.persistence.repositories.organizations import SQLAlchemyOrganizationRepository
from hub.infra.persistence.repositories.projects import SQLAlchemyProjectRepository
from hub.infra.persistence.repositories.resource import SQLAlchemyResourceRepository
from hub.infra.persistence.repositories.services import SQLAlchemyServiceRepository
from hub.infra.persistence.repositories.source_control_connection import (
    SQLAlchemyGitHubAuthorizationAttemptStore,
    SQLAlchemySourceControlConnectionRepository,
    SQLAlchemySourceControlQueries,
)
from hub.infra.persistence.repositories.source_preparation import (
    SQLAlchemySourcePreparationRepository,
)
from hub.infra.persistence.resource_reader import SQLAlchemyResourceReader
from hub.infra.resource_catalog import create_approved_resource_catalog
from hub.infra.security.server_credentials import (
    Ed25519DeploymentKeyGenerator,
    FernetServerCredentialCipher,
)
from hub.infra.source_control.archive import ZipSourceArchiveInspector
from hub.infra.source_control.authorization_access import ActionGitHubAuthorizationAccess
from hub.infra.source_control.github.authorization import GitHubAuthorization
from hub.infra.source_control.github.client import GitHubClient
from hub.infra.source_control.github.configuration import GitHubConfiguration
from hub.infra.source_control.github.delivery import GitHubDelivery
from hub.infra.source_control.github.repositories import GitHubRepositories
from hub.infra.source_control.github.source import GitHubSource
from hub.infra.source_control.repository_access import ActionGitHubRepositoryAccess
from identity.contracts import IdentityFacade as IdentityFacadeContract
from shared.authorization.credentials import RequestCredentials
from shared.mediator import HandlerRegistry


class HubModule(Provider):
    """Register Hub handlers, provider clients, and scoped repositories."""

    facade_contract = alias(HubFacade, provides=HubFacadeContract)
    webhook_processor = alias(HubFacade, provides=GitHubWebhookProcessor)

    @provide(scope=Scope.REQUEST)
    def facade(
        self,
        container: AsyncContainer,
        identity: IdentityFacadeContract,
        credentials: RequestCredentials,
    ) -> HubFacade:
        return HubFacade(container, identity, credentials, self._registry)

    authorization_facts_reader = provide(
        SQLAlchemyAuthorizationFactsReader,
        provides=AuthorizationFactsReader,
        scope=Scope.ACTION,
    )

    operation_progress_reader = provide(
        CurrentOperationProgressReader,
        provides=OperationProgressReader,
        scope=Scope.REQUEST,
    )

    github_repository_access = provide(
        ActionGitHubRepositoryAccess,
        provides=GitHubRepositoryAccess,
        scope=Scope.REQUEST,
    )
    github_authorization_access = provide(
        ActionGitHubAuthorizationAccess,
        provides=GitHubAuthorizationAccess,
        scope=Scope.REQUEST,
    )
    aws_customer_connection_access = provide(
        ActionAwsCustomerConnectionAccess,
        provides=AwsCustomerConnectionAccess,
        scope=Scope.REQUEST,
    )
    preview_environment_acceptance_access = provide(
        ActionPreviewEnvironmentAcceptance,
        provides=PreviewEnvironmentAcceptanceAccess,
        scope=Scope.REQUEST,
    )
    hosting_access = provide(
        ActionHostingAccess,
        provides=HostingAccess,
        scope=Scope.REQUEST,
    )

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
    def build_retry_policy(self) -> BuildRetryPolicy:
        return BuildRetryPolicy()

    hosting_configuration_renderer = provide(
        FastApiVpsHostingConfigurationRenderer,
        provides=HostingConfigurationRenderer,
        scope=Scope.APP,
    )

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

    server_deployment_key_generator = provide(
        Ed25519DeploymentKeyGenerator,
        provides=SshDeploymentKeyGenerator,
        scope=Scope.APP,
    )

    @provide(scope=Scope.APP, provides=VpsVerificationProvider)
    def vps_verification_provider(self) -> VpsVerificationProvider:
        return OpenSshVpsVerifier()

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
    def github_client(self, settings: BackendSettings) -> GitHubClient:
        return GitHubClient(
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

    github_authorization = provide(
        GitHubAuthorization, provides=GitHubAuthorizationProvider, scope=Scope.APP
    )

    github_repositories = provide(
        GitHubRepositories,
        provides=GitHubRepositoryProvider,
        scope=Scope.APP,
    )

    github_source = provide(GitHubSource, provides=GitHubSourceProvider, scope=Scope.APP)
    github_configuration = provide(
        GitHubConfiguration, provides=GitHubConfigurationProvider, scope=Scope.APP
    )
    github_delivery = provide(GitHubDelivery, provides=GitHubRepositoryReader, scope=Scope.APP)
    github_workflows = provide(GitHubDelivery, provides=GitHubWorkflowReader, scope=Scope.APP)
    github_workflow_executor = provide(
        GitHubDelivery, provides=GitHubWorkflowExecutor, scope=Scope.APP
    )
    github_customer_workflow = provide(
        GitHubDelivery, provides=GitHubCustomerWorkflowProvider, scope=Scope.APP
    )
    github_deployment_environment = provide(
        GitHubDelivery, provides=GitHubDeploymentEnvironmentProvider, scope=Scope.APP
    )
    github_deployment_reader = provide(
        GitHubDelivery, provides=GitHubDeploymentReader, scope=Scope.APP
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
    connected_repository_repository = provide(
        SQLAlchemyConnectedRepositoryRepository,
        provides=ConnectedRepositoryRepository,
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
        SQLAlchemyTransactionalOutbox,
        provides=TransactionalOutbox,
        scope=Scope.ACTION,
    )

    build_repository = provide(SQLAlchemyBuildRepository, scope=Scope.ACTION)
    build_write_port = alias(SQLAlchemyBuildRepository, provides=BuildRepository)
    build_log_port = alias(SQLAlchemyBuildRepository, provides=BuildLogReader)

    deployment_repository = provide(SQLAlchemyDeploymentRepository, scope=Scope.ACTION)
    deployment_write_port = alias(SQLAlchemyDeploymentRepository, provides=DeploymentRepository)
    deployment_read_port = alias(SQLAlchemyDeploymentRepository, provides=DeploymentReader)
    deployment_log_port = alias(SQLAlchemyDeploymentRepository, provides=DeploymentLogReader)

    environment_instance_repository = provide(
        SQLAlchemyEnvironmentInstanceRepository, scope=Scope.ACTION
    )
    environment_instance_write_port = alias(
        SQLAlchemyEnvironmentInstanceRepository, provides=EnvironmentInstanceRepository
    )
    environment_instance_read_port = alias(
        SQLAlchemyEnvironmentInstanceRepository, provides=EnvironmentInstanceReader
    )

    service_repository = provide(
        SQLAlchemyServiceRepository,
        provides=ServiceRepository,
        scope=Scope.ACTION,
    )
    project_repository = provide(SQLAlchemyProjectRepository, scope=Scope.ACTION)
    project_write_port = alias(SQLAlchemyProjectRepository, provides=ProjectRepository)
    project_read_port = alias(SQLAlchemyProjectRepository, provides=GetProjectReader)
    project_list_port = alias(SQLAlchemyProjectRepository, provides=ListProjectsReader)

    organization_repository = provide(SQLAlchemyOrganizationRepository, scope=Scope.ACTION)
    organization_write_port = alias(
        SQLAlchemyOrganizationRepository, provides=OrganizationRepository
    )
    organization_list_port = alias(
        SQLAlchemyOrganizationRepository, provides=OrganizationListReader
    )
    organization_invitation_port = alias(
        SQLAlchemyOrganizationRepository, provides=OrganizationInvitationReader
    )
    organization_members_port = alias(
        SQLAlchemyOrganizationRepository, provides=OrganizationMembersReader
    )

    project_membership_repository = provide(
        SQLAlchemyProjectMembershipRepository, scope=Scope.ACTION
    )
    project_membership_write_port = alias(
        SQLAlchemyProjectMembershipRepository, provides=ProjectMembershipRepository
    )
    project_membership_read_port = alias(
        SQLAlchemyProjectMembershipRepository, provides=ListProjectMembersReader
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
    resource_reader = provide(
        SQLAlchemyResourceReader,
        provides=ResourceReader,
        scope=Scope.ACTION,
    )
