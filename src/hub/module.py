"""Hub bounded-context Dishka module."""

from datetime import timedelta
from uuid import UUID

from dishka import AsyncContainer, Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession

from backend_settings import BackendSettings
from hub.application.interfaces.delivery import (
    BuildLogReader,
    BuildRepository,
    BuildTaskScheduler,
    DeploymentLogReader,
    DeploymentReader,
    DeploymentRepository,
    DeploymentTaskScheduler,
)
from hub.application.interfaces.environments import (
    EnvironmentInstanceReader,
    EnvironmentInstanceRepository,
    PullRequestPreviewCleanupScheduler,
)
from hub.application.interfaces.infrastructure import (
    AwsConnectionVerifier,
    AwsCustomerConnectionRepository,
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerConfigurationScheduler,
    ServerCredentialCipher,
    ServerVerificationRepository,
    ServerVerificationScheduler,
    SshDeploymentKeyGenerator,
    TerraformRunRepository,
    TerraformRunScheduler,
    TerraformStackRepository,
    VpsVerificationProvider,
)
from hub.application.interfaces.onboarding import (
    HostingConfigurationRenderer,
    ProjectOnboardingRepository,
)
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.interfaces.projects import ProjectMembershipRepository, ProjectRepository
from hub.application.interfaces.resources import (
    ResourceOperationScheduler,
    ResourceRepository,
)
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubAuthorizationAttemptStore,
    GitHubAuthorizationProvider,
    GitHubAuthorizationSettings,
    GitHubConfigurationProvider,
    GitHubDeliveryProvider,
    GitHubRepositoryProvider,
    GitHubSourceProvider,
    SourceArchiveInspector,
    SourceControlConnectionRepository,
    SourceControlQueries,
)
from hub.application.interfaces.source_preparation import (
    SourcePreparationRepository,
    SourcePreparationScheduler,
)
from hub.application.organizations.invitations import OrganizationInvitationReader
from hub.application.organizations.list_organization_members import OrganizationMembersReader
from hub.application.organizations.list_organizations import OrganizationListReader
from hub.application.projects.get_project import GetProjectReader
from hub.application.projects.list_project_members import ListProjectMembersReader
from hub.application.projects.list_projects import ListProjectsReader
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.resources.get_operation import OperationProgressReader
from hub.application.resources.reader import ResourceReader
from hub.contracts import HubFacade as HubFacadeContract
from hub.domain.delivery.build import BuildRetryPolicy
from hub.domain.resources.capacity import Capacity, ProjectQuotaConfiguration
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from hub.infra.facade import HubFacade
from hub.infra.hosting.renderer import FastApiVpsHostingConfigurationRenderer
from hub.infra.infrastructure.aws_connection import AwsCustomerAccountVerifier
from hub.infra.infrastructure.openssh import OpenSshVpsVerifier
from hub.infra.operation_progress import CurrentOperationProgressReader
from hub.infra.persistence.authorization_facts import (
    AuthorizationFactsReader,
    SQLAlchemyAuthorizationFactsReader,
)
from hub.infra.persistence.outbox import (
    SqlAlchemyBuildTaskScheduler,
    SqlAlchemyDeploymentTaskScheduler,
    SqlAlchemyPullRequestPreviewCleanupScheduler,
    SqlAlchemyResourceOperationScheduler,
    SqlAlchemyServerConfigurationScheduler,
    SqlAlchemyServerVerificationScheduler,
    SqlAlchemySourcePreparationScheduler,
    SqlAlchemyTerraformRunScheduler,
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
from hub.infra.persistence.repositories.source_preparations import (
    SQLAlchemySourcePreparationRepository,
)
from hub.infra.security.server_credentials import (
    Ed25519DeploymentKeyGenerator,
    FernetServerCredentialCipher,
)
from hub.infra.source_control.archive import ZipSourceArchiveInspector
from hub.infra.source_control.github.authorization import GitHubAuthorization
from hub.infra.source_control.github.client import GitHubClient
from hub.infra.source_control.github.configuration import GitHubConfiguration
from hub.infra.source_control.github.delivery import GitHubDelivery
from hub.infra.source_control.github.repositories import GitHubRepositories
from hub.infra.source_control.github.source import GitHubSource
from identity.contracts import IdentityFacade as IdentityFacadeContract
from identity.contracts import IdentityUserDirectory
from shared.authorization.credentials import RequestCredentials
from shared.infra.dispatch import register_handlers
from shared.mediator import HandlerRegistry


class HubModule(Provider):
    """Register Hub handlers, provider clients, and scoped repositories."""

    @provide(scope=Scope.REQUEST, provides=HubFacadeContract)
    def facade(
        self,
        container: AsyncContainer,
        identity: IdentityFacadeContract,
        credentials: RequestCredentials,
    ) -> HubFacade:
        return HubFacade(container, identity, credentials, self._registry)

    @provide(scope=Scope.ACTION, provides=AuthorizationFactsReader)
    def authorization_facts_reader(
        self, session: AsyncSession, identity_users: IdentityUserDirectory
    ) -> AuthorizationFactsReader:
        return SQLAlchemyAuthorizationFactsReader(session, identity_users)

    operation_progress_reader = provide(
        CurrentOperationProgressReader,
        provides=OperationProgressReader,
        scope=Scope.REQUEST,
    )

    def __init__(self, registry: HandlerRegistry) -> None:
        super().__init__(scope=Scope.ACTION)
        self._registry = registry
        register_handlers(self, registry)

    @provide(scope=Scope.APP)
    def installation_id(self, settings: BackendSettings) -> UUID | None:
        return settings.installation_id

    @provide(scope=Scope.APP)
    def build_target_id(self, settings: BackendSettings) -> str:
        return settings.build_target_id

    @provide(scope=Scope.APP)
    def build_retry_policy(self) -> BuildRetryPolicy:
        return BuildRetryPolicy()

    @provide(scope=Scope.APP, provides=HostingConfigurationRenderer)
    def hosting_configuration_renderer(self) -> HostingConfigurationRenderer:
        return FastApiVpsHostingConfigurationRenderer()

    @provide(scope=Scope.APP)
    def project_quota_policy(self) -> ProjectQuotaConfiguration:
        return ProjectQuotaConfiguration()

    @provide(scope=Scope.APP, provides=ServerCredentialCipher | None)
    def server_credential_cipher(self, settings: BackendSettings) -> ServerCredentialCipher | None:
        if (
            settings.customer_server_credential_key is None
            or settings.customer_server_credential_key_id is None
        ):
            return None
        return FernetServerCredentialCipher(
            settings.customer_server_credential_key.get_secret_value(),
            settings.customer_server_credential_key_id,
        )

    @provide(scope=Scope.APP, provides=SshDeploymentKeyGenerator)
    def server_deployment_key_generator(self) -> SshDeploymentKeyGenerator:
        return Ed25519DeploymentKeyGenerator()

    @provide(scope=Scope.APP, provides=VpsVerificationProvider)
    def vps_verification_provider(self) -> VpsVerificationProvider:
        return OpenSshVpsVerifier()

    @provide(scope=Scope.APP, provides=AwsConnectionVerifier)
    def aws_connection_verifier(self) -> AwsConnectionVerifier:
        return AwsCustomerAccountVerifier()

    @provide(scope=Scope.APP)
    def approved_catalog(self, settings: BackendSettings) -> ApprovedResourceCatalog:
        from hub.application.resources.catalog import (
            PostgresOption,
            ResourceSize,
            VirtualMachineOption,
        )

        enabled = (
            settings.local_provider_enabled
            and settings.installation_id is not None
            and settings.resource_key is not None
        )
        target = InfrastructureTarget(
            id=settings.docker_target_id,
            name=settings.docker_target_name,
            provider=InfrastructureProvider.DOCKER,
            capabilities=frozenset({TargetCapability.POSTGRES_DATABASE}),
            available=enabled,
            configuration_reference="BACKEND_DOCKER_URL",
            capacity=Capacity(
                settings.local_target_max_resources,
                settings.local_target_max_cpu_millis,
                settings.local_target_max_memory_bytes,
                settings.local_target_max_storage_bytes,
            ),
        )
        build_targets: tuple[InfrastructureTarget, ...] = ()
        if settings.build_provider_enabled:
            assert settings.build_target_max_resources is not None
            assert settings.build_target_max_cpu_millis is not None
            assert settings.build_target_max_memory_bytes is not None
            assert settings.build_target_max_storage_bytes is not None
            build_target = InfrastructureTarget(
                id=settings.build_target_id,
                name=settings.build_target_name,
                provider=InfrastructureProvider.DOCKER,
                capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
                available=True,
                configuration_reference="BACKEND_BUILD_DOCKER_URL",
                capacity=Capacity(
                    settings.build_target_max_resources,
                    settings.build_target_max_cpu_millis,
                    settings.build_target_max_memory_bytes,
                    settings.build_target_max_storage_bytes,
                ),
            )
            build_targets = (build_target,)
        deployment_targets: tuple[InfrastructureTarget, ...] = ()
        if settings.deployment_provider_enabled:
            assert settings.deployment_target_max_resources is not None
            assert settings.deployment_target_max_cpu_millis is not None
            assert settings.deployment_target_max_memory_bytes is not None
            deployment_target = InfrastructureTarget(
                id=settings.deployment_target_id,
                name=settings.deployment_target_name,
                provider=InfrastructureProvider.DOCKER,
                capabilities=frozenset({TargetCapability.CONTAINER_DEPLOYMENT}),
                available=True,
                configuration_reference="BACKEND_DEPLOYMENT_DOCKER_URL",
                capacity=Capacity(
                    settings.deployment_target_max_resources,
                    settings.deployment_target_max_cpu_millis,
                    settings.deployment_target_max_memory_bytes,
                    0,
                ),
            )
            deployment_targets = (deployment_target,)
        vm_targets: tuple[InfrastructureTarget, ...] = ()
        vm_options: tuple[VirtualMachineOption, ...] = ()
        if settings.ec2_vm_provider_enabled:
            assert settings.ec2_vm_target_max_resources is not None
            assert settings.ec2_vm_target_max_cpu_millis is not None
            assert settings.ec2_vm_target_max_memory_bytes is not None
            assert settings.ec2_vm_target_max_storage_bytes is not None
            assert settings.ec2_vm_cpu_millis is not None
            assert settings.ec2_vm_memory_bytes is not None
            assert settings.ec2_vm_root_volume_gib is not None
            assert settings.ec2_vm_image_version is not None
            assert settings.ec2_vm_image_id is not None
            assert settings.ec2_vm_image_owner_id is not None
            assert settings.ec2_vm_instance_type is not None
            vm_target = InfrastructureTarget(
                id=settings.ec2_vm_target_id,
                name=settings.ec2_vm_target_name,
                provider=InfrastructureProvider.AWS_EC2,
                capabilities=frozenset({TargetCapability.VIRTUAL_MACHINE}),
                available=True,
                configuration_reference="BACKEND_EC2_VM_*",
                capacity=Capacity(
                    settings.ec2_vm_target_max_resources,
                    settings.ec2_vm_target_max_cpu_millis,
                    settings.ec2_vm_target_max_memory_bytes,
                    settings.ec2_vm_target_max_storage_bytes,
                ),
            )
            vm_targets = (vm_target,)
            vm_options = (
                VirtualMachineOption(
                    version=settings.ec2_vm_image_version,
                    target_id=vm_target.id,
                    size=ResourceSize(
                        settings.ec2_vm_instance_type,
                        settings.ec2_vm_cpu_millis,
                        settings.ec2_vm_memory_bytes,
                        settings.ec2_vm_root_volume_gib * 1024**3,
                    ),
                    requestable=True,
                    unavailable_reason=None,
                    image_id=settings.ec2_vm_image_id,
                    image_owner_id=settings.ec2_vm_image_owner_id,
                    network_profile_id=settings.ec2_vm_network_profile_id,
                ),
            )
        rds_targets: tuple[InfrastructureTarget, ...] = ()
        rds_options: tuple[PostgresOption, ...] = ()
        if settings.rds_provider_enabled:
            assert settings.rds_storage_gib is not None
            assert settings.rds_cpu_millis is not None
            assert settings.rds_memory_bytes is not None
            assert settings.rds_target_max_resources is not None
            assert settings.rds_target_max_cpu_millis is not None
            assert settings.rds_target_max_memory_bytes is not None
            assert settings.rds_target_max_storage_bytes is not None
            assert settings.rds_postgres_version is not None
            assert settings.rds_instance_class is not None
            rds_target = InfrastructureTarget(
                id=settings.rds_target_id,
                name=settings.rds_target_name,
                provider=InfrastructureProvider.AWS_RDS,
                capabilities=frozenset({TargetCapability.POSTGRES_DATABASE}),
                available=(
                    settings.installation_id is not None and settings.resource_key is not None
                ),
                configuration_reference="BACKEND_RDS_*",
                capacity=Capacity(
                    settings.rds_target_max_resources,
                    settings.rds_target_max_cpu_millis,
                    settings.rds_target_max_memory_bytes,
                    settings.rds_target_max_storage_bytes,
                ),
                provisioning_timeout=timedelta(hours=2),
            )
            rds_targets = (rds_target,)
            rds_options = (
                PostgresOption(
                    version=settings.rds_postgres_version,
                    target_id=rds_target.id,
                    size=ResourceSize(
                        settings.rds_instance_class,
                        settings.rds_cpu_millis,
                        settings.rds_memory_bytes,
                        settings.rds_storage_gib * 1024**3,
                    ),
                    requestable=rds_target.available,
                    unavailable_reason=None if rds_target.available else "provider_not_enabled",
                ),
            )
        if deployment_targets and deployment_targets[0].id == target.id:
            deployment_target = deployment_targets[0]
            target = InfrastructureTarget(
                id=target.id,
                name=target.name,
                provider=target.provider,
                capabilities=target.capabilities | deployment_target.capabilities,
                available=target.available and deployment_target.available,
                configuration_reference=target.configuration_reference,
                capacity=Capacity(
                    target.capacity.resources + deployment_target.capacity.resources,
                    target.capacity.cpu_millis + deployment_target.capacity.cpu_millis,
                    target.capacity.memory_bytes + deployment_target.capacity.memory_bytes,
                    target.capacity.storage_bytes + deployment_target.capacity.storage_bytes,
                ),
            )
            deployment_targets = ()
        return ApprovedResourceCatalog(
            (
                PostgresOption(
                    version=settings.postgres_version,
                    target_id=target.id,
                    requestable=enabled,
                    unavailable_reason=None if enabled else "provider_not_enabled",
                ),
                *rds_options,
            ),
            targets=(target, *build_targets, *deployment_targets, *vm_targets, *rds_targets),
            virtual_machines=vm_options,
        )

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
        GitHubRepositories, provides=GitHubRepositoryProvider, scope=Scope.APP
    )
    github_source = provide(GitHubSource, provides=GitHubSourceProvider, scope=Scope.APP)
    github_configuration = provide(
        GitHubConfiguration, provides=GitHubConfigurationProvider, scope=Scope.APP
    )
    github_delivery = provide(GitHubDelivery, provides=GitHubDeliveryProvider, scope=Scope.APP)

    @provide(scope=Scope.APP, provides=GitHubAuthorizationSettings)
    def github_authorization_settings(
        self, settings: BackendSettings
    ) -> GitHubAuthorizationSettings:
        return settings

    @provide(scope=Scope.APP, provides=SourceArchiveInspector)
    def source_archive_inspector(self) -> SourceArchiveInspector:
        return ZipSourceArchiveInspector()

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
        SQLAlchemySourcePreparationRepository, scope=Scope.ACTION
    )

    @provide(scope=Scope.ACTION, provides=SourcePreparationRepository)
    def source_preparation_write_repository(
        self, repository: SQLAlchemySourcePreparationRepository
    ) -> SourcePreparationRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=SourcePreparationScheduler)
    def source_preparation_scheduler(self, session: AsyncSession) -> SourcePreparationScheduler:
        return SqlAlchemySourcePreparationScheduler(session)

    build_repository = provide(SQLAlchemyBuildRepository, scope=Scope.ACTION)
    deployment_repository = provide(SQLAlchemyDeploymentRepository, scope=Scope.ACTION)
    service_repository = provide(SQLAlchemyServiceRepository, scope=Scope.ACTION)
    environment_instance_repository = provide(
        SQLAlchemyEnvironmentInstanceRepository, scope=Scope.ACTION
    )

    @provide(scope=Scope.ACTION, provides=BuildRepository)
    def build_write_repository(self, repository: SQLAlchemyBuildRepository) -> BuildRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=BuildLogReader)
    def build_log_reader(self, repository: SQLAlchemyBuildRepository) -> BuildLogReader:
        return repository

    @provide(scope=Scope.ACTION, provides=BuildTaskScheduler)
    def build_task_scheduler(self, session: AsyncSession) -> BuildTaskScheduler:
        return SqlAlchemyBuildTaskScheduler(session)

    @provide(scope=Scope.ACTION, provides=DeploymentTaskScheduler)
    def deployment_task_scheduler(self, session: AsyncSession) -> DeploymentTaskScheduler:
        return SqlAlchemyDeploymentTaskScheduler(session)

    @provide(scope=Scope.ACTION, provides=PullRequestPreviewCleanupScheduler)
    def pull_request_preview_cleanup_scheduler(
        self, session: AsyncSession
    ) -> PullRequestPreviewCleanupScheduler:
        return SqlAlchemyPullRequestPreviewCleanupScheduler(session)

    @provide(scope=Scope.ACTION, provides=DeploymentRepository)
    def deployment_write_repository(
        self, repository: SQLAlchemyDeploymentRepository
    ) -> DeploymentRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=DeploymentReader)
    def deployment_read_repository(
        self, repository: SQLAlchemyDeploymentRepository
    ) -> DeploymentReader:
        return repository

    @provide(scope=Scope.ACTION, provides=DeploymentLogReader)
    def deployment_log_reader(
        self, repository: SQLAlchemyDeploymentRepository
    ) -> DeploymentLogReader:
        return repository

    @provide(scope=Scope.ACTION, provides=EnvironmentInstanceRepository)
    def environment_instance_write_repository(
        self, repository: SQLAlchemyEnvironmentInstanceRepository
    ) -> EnvironmentInstanceRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=EnvironmentInstanceReader)
    def environment_instance_reader(
        self, repository: SQLAlchemyEnvironmentInstanceRepository
    ) -> EnvironmentInstanceReader:
        return repository

    @provide(scope=Scope.ACTION, provides=ServiceRepository)
    def service_write_repository(
        self, repository: SQLAlchemyServiceRepository
    ) -> ServiceRepository:
        return repository

    project_repository = provide(SQLAlchemyProjectRepository, scope=Scope.ACTION)
    organization_repository = provide(SQLAlchemyOrganizationRepository, scope=Scope.ACTION)
    onboarding_repository = provide(SQLAlchemyProjectOnboardingRepository, scope=Scope.ACTION)
    customer_vps_repository = provide(SQLAlchemyCustomerVpsRepository, scope=Scope.ACTION)
    server_verification_repository = provide(
        SQLAlchemyServerVerificationRepository, scope=Scope.ACTION
    )
    server_configuration_repository = provide(
        SQLAlchemyServerConfigurationRepository, scope=Scope.ACTION
    )
    aws_customer_connection_repository = provide(
        SQLAlchemyAwsCustomerConnectionRepository, scope=Scope.ACTION
    )
    terraform_stack_repository = provide(SQLAlchemyTerraformStackRepository, scope=Scope.ACTION)
    terraform_run_repository = provide(SQLAlchemyTerraformRunRepository, scope=Scope.ACTION)

    @provide(scope=Scope.ACTION, provides=CustomerVpsRepository)
    def customer_vps_write_repository(
        self, repository: SQLAlchemyCustomerVpsRepository
    ) -> CustomerVpsRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=ServerVerificationRepository)
    def server_verification_write_repository(
        self, repository: SQLAlchemyServerVerificationRepository
    ) -> ServerVerificationRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=ServerVerificationScheduler)
    def server_verification_scheduler(self, session: AsyncSession) -> ServerVerificationScheduler:
        return SqlAlchemyServerVerificationScheduler(session)

    @provide(scope=Scope.ACTION, provides=ServerConfigurationRepository)
    def server_configuration_write_repository(
        self, repository: SQLAlchemyServerConfigurationRepository
    ) -> ServerConfigurationRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=ServerConfigurationScheduler)
    def server_configuration_scheduler(self, session: AsyncSession) -> ServerConfigurationScheduler:
        return SqlAlchemyServerConfigurationScheduler(session)

    @provide(scope=Scope.ACTION, provides=AwsCustomerConnectionRepository)
    def aws_customer_connection_write_repository(
        self, repository: SQLAlchemyAwsCustomerConnectionRepository
    ) -> AwsCustomerConnectionRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=TerraformStackRepository)
    def terraform_stack_write_repository(
        self, repository: SQLAlchemyTerraformStackRepository
    ) -> TerraformStackRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=TerraformRunRepository)
    def terraform_run_write_repository(
        self, repository: SQLAlchemyTerraformRunRepository
    ) -> TerraformRunRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=TerraformRunScheduler)
    def terraform_run_scheduler(self, session: AsyncSession) -> TerraformRunScheduler:
        return SqlAlchemyTerraformRunScheduler(session)

    @provide(scope=Scope.ACTION, provides=OrganizationRepository)
    def organization_write_repository(
        self, repository: SQLAlchemyOrganizationRepository
    ) -> OrganizationRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=ProjectOnboardingRepository)
    def project_onboarding_repository(
        self, repository: SQLAlchemyProjectOnboardingRepository
    ) -> ProjectOnboardingRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=OrganizationListReader)
    def organization_list_reader(
        self, repository: SQLAlchemyOrganizationRepository
    ) -> OrganizationListReader:
        return repository

    @provide(scope=Scope.ACTION, provides=OrganizationInvitationReader)
    def organization_invitation_reader(
        self, repository: SQLAlchemyOrganizationRepository
    ) -> OrganizationInvitationReader:
        return repository

    @provide(scope=Scope.ACTION, provides=OrganizationMembersReader)
    def organization_members_reader(
        self, repository: SQLAlchemyOrganizationRepository
    ) -> OrganizationMembersReader:
        return repository

    @provide(scope=Scope.ACTION, provides=ProjectMembershipRepository)
    def membership_write_repository(
        self, session: AsyncSession, identity_users: IdentityUserDirectory
    ) -> ProjectMembershipRepository:
        return SQLAlchemyProjectMembershipRepository(session, identity_users)

    @provide(scope=Scope.ACTION, provides=ListProjectMembersReader)
    def membership_list_reader(
        self, session: AsyncSession, identity_users: IdentityUserDirectory
    ) -> ListProjectMembersReader:
        return SQLAlchemyProjectMembershipRepository(session, identity_users)

    @provide(scope=Scope.ACTION, provides=ProjectRepository)
    def project_write_repository(
        self, repository: SQLAlchemyProjectRepository
    ) -> ProjectRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=GetProjectReader)
    def get_project_reader(self, repository: SQLAlchemyProjectRepository) -> GetProjectReader:
        return repository

    @provide(scope=Scope.ACTION, provides=ListProjectsReader)
    def list_projects_reader(self, repository: SQLAlchemyProjectRepository) -> ListProjectsReader:
        return repository

    resource_repository = provide(SQLAlchemyResourceRepository, scope=Scope.ACTION)

    @provide(scope=Scope.ACTION, provides=ResourceOperationScheduler)
    def resource_operation_scheduler(self, session: AsyncSession) -> ResourceOperationScheduler:
        return SqlAlchemyResourceOperationScheduler(session)

    @provide(scope=Scope.ACTION, provides=ResourceRepository)
    def resource_write_repository(
        self, repository: SQLAlchemyResourceRepository
    ) -> ResourceRepository:
        return repository

    @provide(scope=Scope.ACTION, provides=ResourceReader)
    def resource_reader(self, repository: SQLAlchemyResourceRepository) -> ResourceReader:
        return repository
