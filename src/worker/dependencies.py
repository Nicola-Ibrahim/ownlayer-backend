"""Bind application worker dependencies at the worker process boundary."""

from collections.abc import AsyncIterator, Iterator

from dishka import Provider, Scope, alias, provide
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend_settings import BackendSettings
from shared.db.engine import create_async_database_engine
from shared.outbox.writer import SQLAlchemyOutboxWriter
from worker.jobs.builds.build_image import BuildImageJob
from worker.jobs.builds.context import BackendImageBuildExecutionContextReader
from worker.jobs.builds.contracts import (
    CustomerWorkflowImageBuildProvider,
    ImageBuilder,
    ImageBuildExecutionContextReader,
    ImageBuildSourceProvider,
)
from worker.jobs.builds.customer_workflow import CustomerWorkflowImageBuildJob
from worker.jobs.builds.execution_contracts import WorkerImageBuildExecutionRepository
from worker.jobs.builds.recovery import RecoverImageBuildExecutionsJob
from worker.jobs.deployments.context import (
    BackendCustomerWorkflowDeploymentContextReader,
    BackendDeploymentDatabaseContextReader,
    BackendDeploymentRuntimeContextReader,
    BackendPreviewApplicationDeploymentExecution,
    BackendPreviewCleanupExecution,
    DisabledPreviewCleanupExecution,
)
from worker.jobs.deployments.contracts import (
    ContainerDeploymentProvider,
    CustomerWorkflowDeploymentContextReader,
    CustomerWorkflowDeploymentProvider,
    DeploymentDatabaseContextReader,
    DeploymentEffectGuard,
    DeploymentRetryPolicy,
    DeploymentRuntimeContextReader,
    DeploymentRuntimeEnvironmentReader,
    PreviewApplicationDeploymentExecution,
)
from worker.jobs.deployments.customer_workflow_execute import ExecuteCustomerDeploymentWorkflowJob
from worker.jobs.deployments.environment_cleanup import (
    BackendEnvironmentCleanupRequester,
    DisabledEnvironmentCleanupRequester,
)
from worker.jobs.deployments.execute import ExecuteDeploymentOperationJob
from worker.jobs.deployments.execution_contracts import (
    RecoverDeploymentOperationsJob,
    WorkerDeploymentExecutionRepository,
)
from worker.jobs.deployments.maintenance import (
    CleanupPullRequestPreviewsJob,
    EnvironmentCleanupRequester,
    ExpireEnvironmentInstancesJob,
    PreviewCleanupExecution,
    SweepClosedPullRequestPreviewsJob,
)
from worker.jobs.deployments.preview import DeployPreviewJob
from worker.jobs.hosting.configure_delivery import ConfigureHostingDeliveryJob
from worker.jobs.hosting.context import (
    BackendHostingExecutionContextReader,
    BackendHostingServerCredentialContextReader,
)
from worker.jobs.hosting.contracts import (
    HostingConfigurationRenderer,
    HostingExecutionContextReader,
    HostingServerCredentialContextReader,
)
from worker.jobs.hosting.disconnect_delivery import DisconnectHostingDeliveryJob
from worker.jobs.hosting.publish_configuration import PublishHostingConfigurationJob
from worker.jobs.outbox_contracts import OutboxRecovery, WorkerOutbox
from worker.jobs.repositories.create_private_repository import CreatePrivateRepositoryJob
from worker.jobs.resources.context import BackendResourceExecutionContextReader
from worker.jobs.resources.contracts import (
    ComputeProvider,
    DatabaseProvider,
    ResourceExecutionContextReader,
    ResourceExecutionRepository,
)
from worker.jobs.resources.execute_operation import (
    ExecuteResourceOperationJob,
)
from worker.jobs.resources.expiration import ExpireResourceLeasesJob
from worker.jobs.resources.reconciliation import RequestResourceReconciliationJob
from worker.jobs.resources.recovery import RecoverResourceOperationsJob
from worker.jobs.servers.configure import ConfigureServerJob, ServerConfigurationContextReader
from worker.jobs.servers.contracts import (
    ServerConfigurator,
    ServerVerificationExecution,
    VpsVerificationProvider,
)
from worker.jobs.servers.recover_verifications import RecoverServerVerificationsJob
from worker.jobs.servers.verify import (
    ServerVerificationContextReader,
    VerifyServerJob,
)
from worker.jobs.source_control.context import (
    BackendExternalSourceOperationExecution,
    BackendGitHubExecutionContextReader,
)
from worker.jobs.source_control.contracts import (
    ExternalSourceOperationExecution,
    GitHubExecutionContextReader,
    SourceArchiveInspector,
)
from worker.jobs.source_control.prepare_source import PrepareSourceJob
from worker.jobs.source_control.publish_source_import import PublishSourceImportJob
from worker.jobs.terraform.contracts import TerraformExecutor
from worker.jobs.terraform.execute import ExecuteTerraformJob, TerraformExecutionContextReader
from worker.persistence.deployment_execution_repository import (
    SQLAlchemyWorkerDeploymentExecutionRepository,
)
from worker.persistence.effect_guards import (
    PostgresDeploymentEffectGuard,
)
from worker.persistence.image_build_execution_repository import (
    SQLAlchemyWorkerImageBuildExecutionRepository,
)
from worker.persistence.infrastructure_execution import (
    SQLAlchemyServerConfigurationExecution,
    SQLAlchemyTerraformExecution,
)
from worker.persistence.outbox_recovery import SQLAlchemyOutboxRecovery
from worker.persistence.resource_execution import SQLAlchemyWorkerResourceExecutionRepository
from worker.persistence.runtime_environment import BackendDeploymentRuntimeEnvironmentReader
from worker.persistence.server_verification_execution import SQLAlchemyServerVerificationExecution
from worker.providers.ansible.configurator import AnsibleCustomerVpsConfigurator
from worker.providers.ansible.openssh import OpenSshVpsVerifier
from worker.providers.aws.ec2_vm import AwsEc2VirtualMachineProvider
from worker.providers.aws.rds_postgres import AwsRdsPostgresProvider
from worker.providers.docker.container_runtime import DockerContainerRuntime
from worker.providers.docker.image_builder import DockerImageBuilder
from worker.providers.docker.postgres import DockerPostgresProvider
from worker.providers.docker.registry_auth import (
    AwsEcrRegistryAuthenticator,
    RegistryAuthenticator,
    StaticRegistryAuthenticator,
    aws_ecr_registry_identity,
)
from worker.providers.github.actions_build import GitHubActionsImageBuildProvider
from worker.providers.github.actions_deployment import GitHubActionsDeploymentProvider
from worker.providers.github.archive import ZipSourceArchiveInspector
from worker.providers.github.build_source import GitHubImageBuildSourceProvider
from worker.providers.github.builds import GitHubBuilds
from worker.providers.github.client import GitHubClient
from worker.providers.github.configuration import GitHubConfiguration
from worker.providers.github.contracts import (
    GitHubConfigurationPublisher,
    GitHubDeploymentProvider,
    GitHubPullRequestReader,
    GitHubRepositoryPublisher,
    GitHubSourceProvider,
    GitHubWorkflowProvider,
    GitHubWriteAuthorization,
)
from worker.providers.github.deployments import GitHubDeployments
from worker.providers.github.repositories import GitHubRepositories
from worker.providers.github.source import GitHubSource
from worker.providers.hosting.configuration_renderer import FastApiVpsHostingConfigurationRenderer
from worker.providers.terraform.executor import AwsTerraformExecutor
from worker.settings import InfrastructureWorkerSettings, ServerVerificationWorkerSettings


def _registry_authenticator(
    *, registry: str, username: str | None, password: str | None
) -> RegistryAuthenticator:
    ecr = aws_ecr_registry_identity(registry)
    if ecr is not None:
        if username is not None or password is not None:
            raise RuntimeError("AWS ECR authentication must use the worker AWS identity")
        return AwsEcrRegistryAuthenticator.from_aws_default_chain(
            registry=registry,
            account_id=ecr[0],
            region=ecr[1],
        )
    if username is None or password is None:
        raise RuntimeError("Non-ECR OCI registries require a username and password")
    return StaticRegistryAuthenticator(username, password)


class ApplicationWorkerProvider(Provider):
    outbox_recovery = provide(
        SQLAlchemyOutboxRecovery,
        provides=OutboxRecovery,
        scope=Scope.APP,
    )

    recover_build_executions = provide(RecoverImageBuildExecutionsJob, scope=Scope.REQUEST)

    @provide(scope=Scope.REQUEST)
    def expire_resource_leases_job(
        self, settings: ServerVerificationWorkerSettings
    ) -> ExpireResourceLeasesJob | None:
        if not any(
            (
                settings.local_provider_enabled,
                settings.rds_provider_enabled,
                settings.ec2_vm_provider_enabled,
            )
        ):
            return None
        if settings.backend_context_url is None or settings.backend_context_token is None:
            raise RuntimeError("Enabled resource execution has no Backend context credentials")
        return ExpireResourceLeasesJob(settings.backend_context_url, settings.backend_context_token)

    @provide(scope=Scope.APP, provides=DeploymentDatabaseContextReader | None)
    def deployment_database_context_reader(
        self, settings: ServerVerificationWorkerSettings
    ) -> DeploymentDatabaseContextReader | None:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return None
        return BackendDeploymentDatabaseContextReader(
            settings.backend_context_url, settings.backend_context_token
        )

    @provide(scope=Scope.APP, provides=DeploymentRuntimeContextReader | None)
    def deployment_runtime_context_reader(
        self, settings: ServerVerificationWorkerSettings
    ) -> DeploymentRuntimeContextReader | None:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return None
        return BackendDeploymentRuntimeContextReader(
            settings.backend_context_url, settings.backend_context_token
        )

    @provide(scope=Scope.APP, provides=ImageBuildExecutionContextReader | None)
    def image_build_context_reader(
        self, settings: ServerVerificationWorkerSettings
    ) -> ImageBuildExecutionContextReader | None:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return None
        return BackendImageBuildExecutionContextReader(
            settings.backend_context_url, settings.backend_context_token
        )

    @provide(scope=Scope.APP)
    def deployment_retry_policy(self) -> DeploymentRetryPolicy:
        return DeploymentRetryPolicy()

    worker_image_build_execution_repository = provide(
        SQLAlchemyWorkerImageBuildExecutionRepository,
        provides=WorkerImageBuildExecutionRepository,
        scope=Scope.APP,
    )

    worker_deployment_execution_repository = provide(
        SQLAlchemyWorkerDeploymentExecutionRepository,
        provides=WorkerDeploymentExecutionRepository,
        scope=Scope.APP,
    )

    @provide(scope=Scope.APP, provides=PreviewApplicationDeploymentExecution | None)
    def preview_deployment_execution(
        self, settings: ServerVerificationWorkerSettings
    ) -> PreviewApplicationDeploymentExecution | None:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return None
        return BackendPreviewApplicationDeploymentExecution(
            settings.backend_context_url, settings.backend_context_token
        )

    @provide(scope=Scope.APP, provides=ExternalSourceOperationExecution | None)
    def external_source_operation_execution(
        self, settings: ServerVerificationWorkerSettings
    ) -> ExternalSourceOperationExecution | None:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return None
        return BackendExternalSourceOperationExecution(
            settings.backend_context_url, settings.backend_context_token
        )

    @provide(scope=Scope.APP, provides=DeploymentRuntimeEnvironmentReader)
    def deployment_runtime_environment_reader(
        self,
        context: DeploymentRuntimeContextReader | None,
        database_context: DeploymentDatabaseContextReader | None,
    ) -> DeploymentRuntimeEnvironmentReader:
        return BackendDeploymentRuntimeEnvironmentReader(context, database_context)

    deployment_effect_guard = provide(
        PostgresDeploymentEffectGuard,
        provides=DeploymentEffectGuard,
        scope=Scope.APP,
    )

    @provide(scope=Scope.APP)
    def container_deployment_provider(
        self, settings: BackendSettings
    ) -> Iterator[ContainerDeploymentProvider | None]:
        if not settings.deployment_provider_enabled:
            yield None
            return
        required = (
            settings.deployment_docker_url,
            settings.deployment_tls_ca_pem,
            settings.deployment_tls_certificate_pem,
            settings.deployment_tls_private_key_pem,
            settings.deployment_registry,
            settings.deployment_ingress_domain,
            settings.deployment_ingress_container,
            settings.deployment_routing_key,
            settings.deployment_container_runtime,
            settings.deployment_target_max_cpu_millis,
            settings.deployment_target_max_memory_bytes,
        )
        if any(value is None for value in required):
            raise RuntimeError("Enabled deployments are missing workload runtime configuration")
        assert settings.deployment_docker_url is not None
        assert settings.deployment_tls_ca_pem is not None
        assert settings.deployment_tls_certificate_pem is not None
        assert settings.deployment_tls_private_key_pem is not None
        assert settings.deployment_registry is not None
        assert settings.deployment_ingress_domain is not None
        assert settings.deployment_ingress_container is not None
        assert settings.deployment_routing_key is not None
        assert settings.deployment_container_runtime is not None
        assert settings.deployment_target_max_cpu_millis is not None
        assert settings.deployment_target_max_memory_bytes is not None
        authenticator = _registry_authenticator(
            registry=settings.deployment_registry,
            username=(
                settings.deployment_registry_username.get_secret_value()
                if settings.deployment_registry_username is not None
                else None
            ),
            password=(
                settings.deployment_registry_password.get_secret_value()
                if settings.deployment_registry_password is not None
                else None
            ),
        )
        try:
            provider = DockerContainerRuntime(
                docker_url=settings.deployment_docker_url,
                tls_ca_pem=settings.deployment_tls_ca_pem.get_secret_value(),
                tls_certificate_pem=settings.deployment_tls_certificate_pem.get_secret_value(),
                tls_private_key_pem=settings.deployment_tls_private_key_pem.get_secret_value(),
                registry=settings.deployment_registry,
                registry_authenticator=authenticator,
                ingress_domain=settings.deployment_ingress_domain,
                ingress_container=settings.deployment_ingress_container,
                routing_key=settings.deployment_routing_key.get_secret_value(),
                container_runtime=settings.deployment_container_runtime,
                target_id=settings.deployment_target_id,
                max_cpu_millis=settings.deployment_target_max_cpu_millis,
                max_memory_bytes=settings.deployment_target_max_memory_bytes,
            )
        except Exception:
            authenticator.close()
            raise
        try:
            yield provider
        finally:
            provider.close()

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
        )
        try:
            yield client
        finally:
            await client.aclose()

    github_repositories = provide(GitHubRepositories, scope=Scope.APP)
    github_repository_publisher = alias(GitHubRepositories, provides=GitHubRepositoryPublisher)
    github_write_authorization = alias(GitHubRepositories, provides=GitHubWriteAuthorization)
    github_pull_request_reader = alias(GitHubRepositories, provides=GitHubPullRequestReader)
    github_configuration = provide(
        GitHubConfiguration, provides=GitHubConfigurationPublisher, scope=Scope.APP
    )
    github_source = provide(GitHubSource, provides=GitHubSourceProvider, scope=Scope.APP)
    source_archive_inspector = provide(
        ZipSourceArchiveInspector,
        provides=SourceArchiveInspector,
        scope=Scope.APP,
    )
    github_builds = provide(GitHubBuilds, provides=GitHubWorkflowProvider, scope=Scope.APP)
    github_deployments = provide(
        GitHubDeployments, provides=GitHubDeploymentProvider, scope=Scope.APP
    )

    build_source_provider = provide(
        GitHubImageBuildSourceProvider, provides=ImageBuildSourceProvider, scope=Scope.APP
    )
    customer_workflow_build_provider = provide(
        GitHubActionsImageBuildProvider,
        provides=CustomerWorkflowImageBuildProvider,
        scope=Scope.APP,
    )
    customer_workflow_deployment_provider = provide(
        GitHubActionsDeploymentProvider,
        provides=CustomerWorkflowDeploymentProvider,
        scope=Scope.APP,
    )

    @provide(scope=Scope.REQUEST)
    def image_build_job(
        self,
        repository: WorkerImageBuildExecutionRepository,
        source: ImageBuildSourceProvider,
        builder: ImageBuilder | None,
        context_reader: ImageBuildExecutionContextReader | None,
        settings: BackendSettings,
    ) -> BuildImageJob:
        return BuildImageJob(
            repository,
            source,
            builder,
            context_reader,
            execution_timeout_seconds=settings.build_execution_timeout_seconds,
        )

    @provide(scope=Scope.REQUEST)
    def customer_workflow_build_worker(
        self,
        repository: WorkerImageBuildExecutionRepository,
        provider: CustomerWorkflowImageBuildProvider,
        context_reader: ImageBuildExecutionContextReader | None,
    ) -> CustomerWorkflowImageBuildJob:
        return CustomerWorkflowImageBuildJob(repository, provider, context_reader)

    @provide(scope=Scope.REQUEST)
    def application_deployment_job(
        self,
        repository: WorkerDeploymentExecutionRepository,
        provider: ContainerDeploymentProvider | None,
        runtime_environment: DeploymentRuntimeEnvironmentReader,
    ) -> ExecuteDeploymentOperationJob:
        return ExecuteDeploymentOperationJob(repository, provider, runtime_environment)

    @provide(scope=Scope.REQUEST)
    def deployment_execution_recovery(
        self, repository: WorkerDeploymentExecutionRepository
    ) -> RecoverDeploymentOperationsJob:
        return RecoverDeploymentOperationsJob(repository)

    @provide(scope=Scope.APP, provides=CustomerWorkflowDeploymentContextReader | None)
    def customer_workflow_deployment_context_reader(
        self, settings: ServerVerificationWorkerSettings
    ) -> CustomerWorkflowDeploymentContextReader | None:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return None
        return BackendCustomerWorkflowDeploymentContextReader(
            settings.backend_context_url, settings.backend_context_token
        )

    @provide(scope=Scope.REQUEST)
    def customer_workflow_deployment_worker(
        self,
        repository: WorkerDeploymentExecutionRepository,
        provider: CustomerWorkflowDeploymentProvider,
        context_reader: CustomerWorkflowDeploymentContextReader | None,
    ) -> ExecuteCustomerDeploymentWorkflowJob:
        return ExecuteCustomerDeploymentWorkflowJob(repository, provider, context_reader)

    @provide(scope=Scope.REQUEST)
    def source_preparation_worker(
        self,
        execution: ExternalSourceOperationExecution | None,
        github: GitHubSourceProvider,
        inspector: SourceArchiveInspector,
        recovery: OutboxRecovery,
    ) -> PrepareSourceJob | None:
        if execution is None:
            return None
        return PrepareSourceJob(execution, github, inspector, recovery)

    @provide(scope=Scope.APP)
    def image_builder(self, settings: BackendSettings) -> Iterator[ImageBuilder | None]:
        if not settings.build_provider_enabled:
            yield None
            return
        if any(
            value is None
            for value in (
                settings.build_docker_url,
                settings.build_tls_ca_pem,
                settings.build_tls_certificate_pem,
                settings.build_tls_private_key_pem,
                settings.build_registry,
                settings.build_target_max_cpu_millis,
                settings.build_target_max_memory_bytes,
            )
        ):
            raise RuntimeError("Enabled image builds are missing worker configuration")
        assert settings.build_docker_url is not None
        assert settings.build_tls_ca_pem is not None
        assert settings.build_tls_certificate_pem is not None
        assert settings.build_tls_private_key_pem is not None
        assert settings.build_registry is not None
        assert settings.build_target_max_cpu_millis is not None
        assert settings.build_target_max_memory_bytes is not None
        assert settings.build_target_max_resources is not None
        authenticator = _registry_authenticator(
            registry=settings.build_registry,
            username=(
                settings.build_registry_username.get_secret_value()
                if settings.build_registry_username is not None
                else None
            ),
            password=(
                settings.build_registry_password.get_secret_value()
                if settings.build_registry_password is not None
                else None
            ),
        )
        try:
            provider = DockerImageBuilder(
                docker_url=settings.build_docker_url,
                tls_ca_pem=settings.build_tls_ca_pem.get_secret_value(),
                tls_certificate_pem=settings.build_tls_certificate_pem.get_secret_value(),
                tls_private_key_pem=settings.build_tls_private_key_pem.get_secret_value(),
                registry=settings.build_registry,
                registry_authenticator=authenticator,
                max_cpu_millis=(
                    settings.build_target_max_cpu_millis // settings.build_target_max_resources
                ),
                max_memory_bytes=(
                    settings.build_target_max_memory_bytes // settings.build_target_max_resources
                ),
            )
        except Exception:
            authenticator.close()
            raise
        try:
            yield provider
        finally:
            provider.close()


class ResourceWorkerProvider(Provider):
    """Compose resource execution from Worker-owned persistence and Backend context."""

    recover_resource_operations = provide(RecoverResourceOperationsJob, scope=Scope.REQUEST)

    @provide(scope=Scope.REQUEST)
    def request_resource_reconciliation_job(
        self,
        worker_settings: ServerVerificationWorkerSettings,
        settings: BackendSettings,
        providers: dict[str, DatabaseProvider | ComputeProvider],
    ) -> RequestResourceReconciliationJob | None:
        if not providers:
            return None
        if (
            worker_settings.backend_context_url is None
            or worker_settings.backend_context_token is None
            or settings.installation_id is None
        ):
            raise RuntimeError("Enabled resource execution has no Backend context credentials")
        return RequestResourceReconciliationJob(
            worker_settings.backend_context_url,
            worker_settings.backend_context_token,
            settings.installation_id,
            providers,
        )

    @provide(scope=Scope.APP)
    def resource_execution_repository(
        self,
        settings: ServerVerificationWorkerSettings,
        sessions: async_sessionmaker[AsyncSession] | None,
    ) -> ResourceExecutionRepository | None:
        enabled = (
            settings.local_provider_enabled
            or settings.rds_provider_enabled
            or settings.ec2_vm_provider_enabled
        )
        if not enabled:
            return None
        if sessions is None:
            raise RuntimeError("Enabled resource execution has no Worker database")
        return SQLAlchemyWorkerResourceExecutionRepository(sessions)

    @provide(scope=Scope.REQUEST)
    def resource_execution_context_reader(
        self, settings: ServerVerificationWorkerSettings
    ) -> ResourceExecutionContextReader | None:
        enabled = (
            settings.local_provider_enabled
            or settings.rds_provider_enabled
            or settings.ec2_vm_provider_enabled
        )
        if not enabled:
            return None
        if settings.backend_context_url is None or settings.backend_context_token is None:
            raise RuntimeError("Enabled resource execution has no Backend context credentials")
        return BackendResourceExecutionContextReader(
            settings.backend_context_url, settings.backend_context_token
        )

    @provide(scope=Scope.APP)
    def resource_providers(
        self, settings: BackendSettings
    ) -> Iterator[dict[str, DatabaseProvider | ComputeProvider]]:
        providers: dict[str, DatabaseProvider | ComputeProvider] = {}
        if settings.local_provider_enabled:
            providers[settings.docker_target_id] = DockerPostgresProvider(
                settings.docker_url,
                settings.postgres_image,
                settings.postgres_version,
                settings.advertised_host,
                settings.docker_tls_ca_pem.get_secret_value()
                if settings.docker_tls_ca_pem
                else None,
                settings.docker_tls_certificate_pem.get_secret_value()
                if settings.docker_tls_certificate_pem
                else None,
                settings.docker_tls_private_key_pem.get_secret_value()
                if settings.docker_tls_private_key_pem
                else None,
                settings.docker_bind_host,
            )
        if settings.rds_provider_enabled:
            rds_required = (
                settings.rds_region,
                settings.rds_subnet_group,
                settings.rds_postgres_version,
                settings.rds_instance_class,
                settings.rds_storage_gib,
                settings.rds_ca_certificate_pem,
            )
            if any(value is None for value in rds_required):
                raise RuntimeError("Enabled AWS RDS provisioning is missing target configuration")
            assert settings.rds_region is not None
            assert settings.rds_subnet_group is not None
            assert settings.rds_postgres_version is not None
            assert settings.rds_instance_class is not None
            assert settings.rds_storage_gib is not None
            assert settings.rds_ca_certificate_pem is not None
            providers[settings.rds_target_id] = AwsRdsPostgresProvider.from_aws_default_chain(
                region=settings.rds_region,
                target_id=settings.rds_target_id,
                postgres_version=settings.rds_postgres_version,
                subnet_group=settings.rds_subnet_group,
                security_group_ids=settings.rds_security_group_ids,
                instance_class=settings.rds_instance_class,
                storage_gib=settings.rds_storage_gib,
                ca_certificate_pem=settings.rds_ca_certificate_pem.get_secret_value(),
            )
        if settings.ec2_vm_provider_enabled:
            ec2_required = (
                settings.ec2_vm_region,
                settings.ec2_vm_image_id,
                settings.ec2_vm_image_owner_id,
                settings.ec2_vm_image_version,
                settings.ec2_vm_instance_type,
                settings.ec2_vm_subnet_id,
                settings.ec2_vm_instance_profile_arn,
                settings.ec2_vm_root_device_name,
                settings.ec2_vm_root_volume_gib,
            )
            if any(value is None for value in ec2_required):
                raise RuntimeError("Enabled EC2 provisioning is missing target configuration")
            assert settings.ec2_vm_region is not None
            assert settings.ec2_vm_image_id is not None
            assert settings.ec2_vm_image_owner_id is not None
            assert settings.ec2_vm_image_version is not None
            assert settings.ec2_vm_instance_type is not None
            assert settings.ec2_vm_subnet_id is not None
            assert settings.ec2_vm_instance_profile_arn is not None
            assert settings.ec2_vm_root_device_name is not None
            assert settings.ec2_vm_root_volume_gib is not None
            providers[settings.ec2_vm_target_id] = (
                AwsEc2VirtualMachineProvider.from_aws_default_chain(
                    region=settings.ec2_vm_region,
                    target_id=settings.ec2_vm_target_id,
                    image_id=settings.ec2_vm_image_id,
                    image_owner_id=settings.ec2_vm_image_owner_id,
                    network_profile_id=settings.ec2_vm_network_profile_id,
                    image_version=settings.ec2_vm_image_version,
                    instance_type=settings.ec2_vm_instance_type,
                    subnet_id=settings.ec2_vm_subnet_id,
                    security_group_ids=settings.ec2_vm_security_group_ids,
                    allowed_peer_security_group_ids=settings.ec2_vm_allowed_peer_security_group_ids,
                    instance_profile_arn=settings.ec2_vm_instance_profile_arn,
                    root_device_name=settings.ec2_vm_root_device_name,
                    root_volume_gib=settings.ec2_vm_root_volume_gib,
                )
            )
        try:
            yield providers
        finally:
            for provider in providers.values():
                provider.close()

    @provide(scope=Scope.REQUEST)
    def resource_operation_job(
        self,
        repository: ResourceExecutionRepository | None,
        context_reader: ResourceExecutionContextReader | None,
        providers: dict[str, DatabaseProvider | ComputeProvider],
    ) -> ExecuteResourceOperationJob | None:
        if repository is None or context_reader is None or not providers:
            return None
        return ExecuteResourceOperationJob(repository, context_reader, providers)


class WorkerExecutionProvider(Provider):
    """Compose application use cases and short worker transaction boundaries."""

    @provide(scope=Scope.ACTION)
    def transactional_outbox(self, session: AsyncSession) -> WorkerOutbox:
        return SQLAlchemyOutboxWriter(session)

    @provide(scope=Scope.APP, provides=GitHubExecutionContextReader | None)
    def github_execution_context_reader(
        self, settings: ServerVerificationWorkerSettings
    ) -> GitHubExecutionContextReader | None:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return None
        return BackendGitHubExecutionContextReader(
            settings.backend_context_url, settings.backend_context_token
        )

    hosting_configuration_renderer = provide(
        FastApiVpsHostingConfigurationRenderer,
        provides=HostingConfigurationRenderer,
        scope=Scope.APP,
    )

    @provide(scope=Scope.APP, provides=HostingExecutionContextReader | None)
    def hosting_execution_context_reader(
        self, settings: ServerVerificationWorkerSettings
    ) -> HostingExecutionContextReader | None:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return None
        return BackendHostingExecutionContextReader(
            settings.backend_context_url, settings.backend_context_token
        )

    @provide(scope=Scope.REQUEST)
    def private_repository_creation_worker(
        self,
        execution: ExternalSourceOperationExecution | None,
        github: GitHubRepositoryPublisher,
        authorization: GitHubWriteAuthorization,
        recovery: OutboxRecovery,
    ) -> CreatePrivateRepositoryJob | None:
        if execution is None:
            return None
        return CreatePrivateRepositoryJob(execution, github, authorization, recovery)

    @provide(scope=Scope.REQUEST)
    def hosting_configuration_publication_worker(
        self,
        execution: HostingExecutionContextReader | None,
        github: GitHubConfigurationPublisher,
        renderer: HostingConfigurationRenderer,
        recovery: OutboxRecovery,
    ) -> PublishHostingConfigurationJob | None:
        if execution is None:
            return None
        return PublishHostingConfigurationJob(execution, github, renderer, recovery)

    @provide(scope=Scope.REQUEST)
    def hosting_delivery_configuration_worker(
        self,
        execution: HostingExecutionContextReader | None,
        github: GitHubDeploymentProvider,
        settings: ServerVerificationWorkerSettings,
        recovery: OutboxRecovery,
    ) -> ConfigureHostingDeliveryJob | None:
        if execution is None:
            return None
        server_context: HostingServerCredentialContextReader | None = None
        if settings.backend_context_url is not None and settings.backend_context_token is not None:
            server_context = BackendHostingServerCredentialContextReader(
                settings.backend_context_url, settings.backend_context_token
            )
        return ConfigureHostingDeliveryJob(execution, github, server_context, recovery)

    @provide(scope=Scope.REQUEST)
    def hosting_delivery_disconnection_worker(
        self,
        execution: HostingExecutionContextReader | None,
        github: GitHubDeploymentProvider,
        recovery: OutboxRecovery,
    ) -> DisconnectHostingDeliveryJob | None:
        if execution is None:
            return None
        return DisconnectHostingDeliveryJob(execution, github, recovery)

    @provide(scope=Scope.REQUEST)
    def source_import_worker(
        self,
        execution: ExternalSourceOperationExecution | None,
        github: GitHubRepositoryPublisher,
        authorization: GitHubWriteAuthorization,
        inspector: SourceArchiveInspector,
        recovery: OutboxRecovery,
    ) -> PublishSourceImportJob | None:
        if execution is None:
            return None
        return PublishSourceImportJob(execution, github, authorization, inspector, recovery)

    @provide(scope=Scope.APP, provides=PreviewCleanupExecution)
    def preview_cleanup_execution(
        self, settings: ServerVerificationWorkerSettings
    ) -> PreviewCleanupExecution:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return DisabledPreviewCleanupExecution()
        return BackendPreviewCleanupExecution(
            settings.backend_context_url, settings.backend_context_token
        )

    @provide(scope=Scope.APP, provides=EnvironmentCleanupRequester)
    def environment_cleanup_requester(
        self, settings: ServerVerificationWorkerSettings
    ) -> EnvironmentCleanupRequester:
        if settings.backend_context_url is None or settings.backend_context_token is None:
            return DisabledEnvironmentCleanupRequester()
        return BackendEnvironmentCleanupRequester(
            settings.backend_context_url, settings.backend_context_token
        )

    expire_environment_instances_job = provide(ExpireEnvironmentInstancesJob, scope=Scope.REQUEST)
    cleanup_pull_request_previews_job = provide(CleanupPullRequestPreviewsJob, scope=Scope.REQUEST)
    sweep_closed_pull_request_previews_job = provide(
        SweepClosedPullRequestPreviewsJob, scope=Scope.REQUEST
    )

    @provide(scope=Scope.REQUEST)
    def preview_deployment_job(
        self,
        execution: PreviewApplicationDeploymentExecution | None,
    ) -> DeployPreviewJob:
        if execution is None:
            raise RuntimeError("Backend preview deployment scheduling is not configured")
        return DeployPreviewJob(execution=execution)


class InfrastructureWorkerProvider(Provider):
    """Infrastructure-provider adapters and durable execution handlers."""

    @provide(scope=Scope.APP, provides=VpsVerificationProvider)
    def vps_verifier(self) -> VpsVerificationProvider:
        return OpenSshVpsVerifier()

    @provide(scope=Scope.APP)
    async def server_verification_sessions(
        self, settings: ServerVerificationWorkerSettings
    ) -> AsyncIterator[async_sessionmaker[AsyncSession] | None]:
        if (
            not (
                settings.enabled
                or settings.configuration_enabled
                or settings.terraform_enabled
                or settings.local_provider_enabled
                or settings.rds_provider_enabled
                or settings.ec2_vm_provider_enabled
            )
            or settings.database_url is None
        ):
            yield None
            return
        engine = create_async_database_engine(settings.database_url.get_secret_value())
        try:
            yield async_sessionmaker(engine, expire_on_commit=False)
        finally:
            await engine.dispose()

    @provide(scope=Scope.APP, provides=ServerVerificationExecution | None)
    def server_verification_execution(
        self,
        settings: ServerVerificationWorkerSettings,
        sessions: async_sessionmaker[AsyncSession] | None,
    ) -> ServerVerificationExecution | None:
        if not settings.enabled:
            return None
        if sessions is None:
            raise RuntimeError("Enabled server verification has no Worker database")
        return SQLAlchemyServerVerificationExecution(sessions)

    @provide(scope=Scope.REQUEST)
    def server_verification_job(
        self,
        execution: ServerVerificationExecution | None,
        settings: ServerVerificationWorkerSettings,
        verifier: VpsVerificationProvider,
    ) -> VerifyServerJob | None:
        if not settings.enabled:
            return None
        if (
            execution is None
            or settings.backend_context_url is None
            or settings.backend_context_token is None
        ):
            raise RuntimeError("Enabled server verification has incomplete execution dependencies")
        return VerifyServerJob(
            execution,
            ServerVerificationContextReader(
                settings.backend_context_url, settings.backend_context_token
            ),
            verifier,
        )

    @provide(scope=Scope.REQUEST)
    def recover_server_verifications_job(
        self,
        settings: ServerVerificationWorkerSettings,
        execution: ServerVerificationExecution | None,
    ) -> RecoverServerVerificationsJob | None:
        if not settings.enabled or execution is None:
            return None
        return RecoverServerVerificationsJob(execution)

    @provide(scope=Scope.APP, provides=ServerConfigurator)
    def server_configurator(self, settings: InfrastructureWorkerSettings) -> ServerConfigurator:
        return AnsibleCustomerVpsConfigurator(settings.customer_vps_playbook_path)

    @provide(scope=Scope.REQUEST)
    def server_configuration_job(
        self,
        sessions: async_sessionmaker[AsyncSession] | None,
        worker_settings: ServerVerificationWorkerSettings,
        settings: InfrastructureWorkerSettings,
        configurator: ServerConfigurator,
    ) -> ConfigureServerJob | None:
        if not settings.customer_server_execution_enabled:
            return None
        if sessions is None:
            raise RuntimeError("Enabled customer server configuration has no Worker database")
        if (
            worker_settings.backend_context_url is None
            or worker_settings.backend_context_token is None
        ):
            raise RuntimeError(
                "Enabled customer server configuration has no Backend context client"
            )
        return ConfigureServerJob(
            SQLAlchemyServerConfigurationExecution(sessions),
            ServerConfigurationContextReader(
                worker_settings.backend_context_url,
                worker_settings.backend_context_token,
            ),
            configurator,
        )

    @provide(scope=Scope.APP, provides=TerraformExecutor)
    def terraform_executor(self, settings: InfrastructureWorkerSettings) -> TerraformExecutor:
        return AwsTerraformExecutor(
            terraform_binary=str(settings.terraform_binary_path),
            blueprint_directory=settings.terraform_blueprint_path,
        )

    @provide(scope=Scope.REQUEST)
    def terraform_execution_job(
        self,
        sessions: async_sessionmaker[AsyncSession] | None,
        worker_settings: ServerVerificationWorkerSettings,
        executor: TerraformExecutor,
        settings: InfrastructureWorkerSettings,
    ) -> ExecuteTerraformJob | None:
        if not settings.terraform_execution_enabled:
            return None
        if sessions is None:
            raise RuntimeError("Enabled customer Terraform execution has no Worker database")
        if (
            worker_settings.backend_context_url is None
            or worker_settings.backend_context_token is None
        ):
            raise RuntimeError("Enabled customer Terraform execution has no Backend context client")
        return ExecuteTerraformJob(
            SQLAlchemyTerraformExecution(sessions),
            TerraformExecutionContextReader(
                worker_settings.backend_context_url,
                worker_settings.backend_context_token,
            ),
            executor,
        )
