"""Bind application worker dependencies at the worker process boundary."""

from collections.abc import AsyncIterator, Iterator

from dishka import Provider, Scope, alias, provide
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend_settings import BackendSettings
from hub.application.interfaces.infrastructure import VpsVerificationProvider
from hub.application.interfaces.provisioning import ResourceCredentialCipher
from hub.application.interfaces.source_control import (
    GitHubCustomerWorkflowProvider,
    GitHubRepositoryReader,
    GitHubSourceProvider,
)
from hub.domain.delivery.build import BuildRetryPolicy
from hub.domain.delivery.deployment import DeploymentRetryPolicy
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.operation import OperationRetryPolicy
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from hub.infra.infrastructure.openssh import OpenSshVpsVerifier
from hub.infra.persistence.outbox import SQLAlchemyTransactionalOutbox
from hub.infra.persistence.repositories.builds import SQLAlchemyBuildRepository
from hub.infra.persistence.repositories.deployments import SQLAlchemyDeploymentRepository
from hub.infra.persistence.repositories.environments import SQLAlchemyEnvironmentInstanceRepository
from hub.infra.security.server_credentials import FernetServerCredentialCipher
from hub.infra.source_control.archive import ZipSourceArchiveInspector
from hub.infra.source_control.github.delivery import GitHubDelivery
from hub.infra.source_control.github.source import GitHubSource
from hub.integrations.github.client import GitHubClient
from worker.application.builds.process import BuildWorkerHandler
from worker.application.builds.process_customer import CustomerWorkflowBuildWorker
from worker.application.builds.recovery import RecoverBuildExecutionsHandler
from worker.application.deployments.maintenance import (
    CleanupPullRequestPreviewsHandler,
    ExpireEnvironmentInstancesHandler,
    PreviewCleanupExecution,
    SweepClosedPullRequestPreviewsHandler,
)
from worker.application.deployments.process import DeploymentWorkerHandler
from worker.application.deployments.process_customer import (
    CustomerWorkflowDeploymentWorker,
)
from worker.application.deployments.process_preview import (
    ProcessPreviewDeploymentHandler,
    RecoverPreviewDeploymentsHandler,
)
from worker.application.deployments.recovery import RecoverDeploymentExecutionsHandler
from worker.application.interfaces.delivery import (
    BuildExecutionQueue,
    BuildSourceProvider,
    ContainerDeploymentProvider,
    CustomerWorkflowBuildProvider,
    CustomerWorkflowDeploymentProvider,
    DeploymentEffectGuard,
    DeploymentExecutionQueue,
    DeploymentRuntimeEnvironmentReader,
    ImageBuilder,
)
from worker.application.interfaces.infrastructure import ServerConfigurator, TerraformExecutor
from worker.application.interfaces.outbox import OutboxRecovery
from worker.application.interfaces.provisioning import (
    ComputeProvider,
    DatabaseCredentialGenerator,
    DatabaseProvider,
    ProvisioningQueue,
)
from worker.application.interfaces.source_preparation import SourcePreparationExecutionQueue
from worker.application.provisioning.expiration import ExpireResourceLeasesHandler
from worker.application.provisioning.process import (
    ResourceWorkerHandler,
)
from worker.application.provisioning.process_configuration import (
    ProcessServerConfigurationHandler,
)
from worker.application.provisioning.process_terraform import ProcessTerraformRunHandler
from worker.application.provisioning.process_verification import (
    ProcessServerVerificationHandler,
)
from worker.application.provisioning.reconciliation import ReconcileResourceProvidersHandler
from worker.application.provisioning.recovery import RecoverResourceOperationsHandler
from worker.application.source_control.process import ProcessSourcePreparationHandler
from worker.application.source_control.recovery import RecoverSourcePreparationsHandler
from worker.providers.ansible.configurator import AnsibleCustomerVpsConfigurator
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
from worker.providers.github.actions_build import GitHubActionsBuildProvider
from worker.providers.github.actions_deployment import GitHubActionsDeploymentProvider
from worker.providers.github.build_source import GitHubBuildSourceProvider
from worker.providers.persistence.builds import SQLAlchemyBuildExecutionQueue
from worker.providers.persistence.deployments import (
    SQLAlchemyDeploymentExecutionQueue,
)
from worker.providers.persistence.effect_guards import (
    PostgresDeploymentEffectGuard,
    PostgresResourceEffectGuard,
)
from worker.providers.persistence.environments import SQLAlchemyPreviewCleanupExecution
from worker.providers.persistence.infrastructure import (
    SQLAlchemyServerConfigurationExecution,
    SQLAlchemyServerVerificationExecution,
    SQLAlchemyTerraformExecution,
)
from worker.providers.persistence.outbox_recovery import SQLAlchemyOutboxRecovery
from worker.providers.persistence.provisioning import (
    SQLAlchemyProvisioningQueue,
)
from worker.providers.persistence.runtime_environment import (
    SQLAlchemyDeploymentRuntimeEnvironmentReader,
)
from worker.providers.persistence.source_preparation import (
    SQLAlchemySourcePreparationExecutionQueue,
)
from worker.providers.security import SecureDatabaseCredentialGenerator
from worker.providers.terraform.executor import AwsTerraformExecutor
from worker.settings import InfrastructureWorkerSettings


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

    @provide(scope=Scope.REQUEST)
    def recover_resource_operations(
        self, queue: ProvisioningQueue | None, recovery: OutboxRecovery
    ) -> RecoverResourceOperationsHandler:
        return RecoverResourceOperationsHandler(queue, recovery)

    @provide(scope=Scope.REQUEST)
    def recover_build_executions(
        self, queue: BuildExecutionQueue, recovery: OutboxRecovery
    ) -> RecoverBuildExecutionsHandler:
        return RecoverBuildExecutionsHandler(queue, recovery)

    @provide(scope=Scope.REQUEST)
    def recover_deployment_executions(
        self, queue: DeploymentExecutionQueue, recovery: OutboxRecovery
    ) -> RecoverDeploymentExecutionsHandler:
        return RecoverDeploymentExecutionsHandler(queue, recovery)

    @provide(scope=Scope.REQUEST)
    def recover_source_preparations(
        self, queue: SourcePreparationExecutionQueue, recovery: OutboxRecovery
    ) -> RecoverSourcePreparationsHandler:
        return RecoverSourcePreparationsHandler(queue, recovery)

    @provide(scope=Scope.APP)
    def deployment_target(self, settings: BackendSettings) -> InfrastructureTarget:
        if (
            not settings.deployment_provider_enabled
            or settings.deployment_target_max_resources is None
            or settings.deployment_target_max_cpu_millis is None
            or settings.deployment_target_max_memory_bytes is None
        ):
            raise RuntimeError("Preview deployment target is not configured")
        return InfrastructureTarget(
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

    database_credential_generator = provide(
        SecureDatabaseCredentialGenerator,
        provides=DatabaseCredentialGenerator,
        scope=Scope.APP,
    )

    @provide(scope=Scope.APP)
    def provisioning_queue(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: BackendSettings,
        cipher: ResourceCredentialCipher | None,
    ) -> ProvisioningQueue | None:
        provider_enabled = (
            settings.local_provider_enabled
            or settings.ec2_vm_provider_enabled
            or settings.rds_provider_enabled
        )
        if not provider_enabled:
            return None
        if settings.installation_id is None:
            raise RuntimeError("Enabled resource provisioning requires a platform installation ID")
        if (settings.local_provider_enabled or settings.rds_provider_enabled) and cipher is None:
            raise RuntimeError("PostgreSQL provisioning requires resource encryption")
        return SQLAlchemyProvisioningQueue(
            sessions,
            settings.installation_id,
            cipher,
            settings.resource_key_id,
        )

    @provide(scope=Scope.APP)
    def operation_retry_policy(self) -> OperationRetryPolicy:
        return OperationRetryPolicy()

    @provide(scope=Scope.APP)
    def build_retry_policy(self) -> BuildRetryPolicy:
        return BuildRetryPolicy()

    @provide(scope=Scope.APP)
    def deployment_retry_policy(self) -> DeploymentRetryPolicy:
        return DeploymentRetryPolicy()

    build_execution_queue = provide(
        SQLAlchemyBuildExecutionQueue,
        provides=BuildExecutionQueue,
        scope=Scope.APP,
    )

    deployment_execution_queue = provide(
        SQLAlchemyDeploymentExecutionQueue,
        provides=DeploymentExecutionQueue,
        scope=Scope.APP,
    )

    source_preparation_execution_queue = provide(
        SQLAlchemySourcePreparationExecutionQueue,
        provides=SourcePreparationExecutionQueue,
        scope=Scope.APP,
    )

    deployment_runtime_environment_reader = provide(
        SQLAlchemyDeploymentRuntimeEnvironmentReader,
        provides=DeploymentRuntimeEnvironmentReader,
        scope=Scope.APP,
    )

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
    def github_client(self, settings: BackendSettings) -> GitHubClient:
        return GitHubClient(
            settings.github_api_url,
            app_id=settings.github_app_id,
            app_private_key=(
                settings.github_app_private_key.get_secret_value()
                if settings.github_app_private_key is not None
                else None
            ),
        )

    github_source = provide(GitHubSource, provides=GitHubSourceProvider, scope=Scope.APP)
    github_delivery = provide(GitHubDelivery, scope=Scope.APP)
    github_customer_workflow = alias(GitHubDelivery, provides=GitHubCustomerWorkflowProvider)
    github_repository_reader = alias(GitHubDelivery, provides=GitHubRepositoryReader)

    @provide(scope=Scope.APP, provides=BuildSourceProvider)
    def build_source_provider(
        self,
        sessions: async_sessionmaker[AsyncSession],
        github: GitHubSourceProvider,
    ) -> BuildSourceProvider:
        return GitHubBuildSourceProvider(sessions, github)

    @provide(scope=Scope.APP, provides=CustomerWorkflowBuildProvider)
    def customer_workflow_build_provider(
        self,
        sessions: async_sessionmaker[AsyncSession],
        github: GitHubCustomerWorkflowProvider,
    ) -> GitHubActionsBuildProvider:
        return GitHubActionsBuildProvider(sessions, github)

    @provide(scope=Scope.APP, provides=CustomerWorkflowDeploymentProvider)
    def customer_workflow_deployment_provider(
        self,
        sessions: async_sessionmaker[AsyncSession],
        github: GitHubCustomerWorkflowProvider,
    ) -> GitHubActionsDeploymentProvider:
        return GitHubActionsDeploymentProvider(sessions, github)

    @provide(scope=Scope.REQUEST)
    def build_worker_handler(
        self,
        queue: BuildExecutionQueue,
        source: BuildSourceProvider,
        builder: ImageBuilder | None,
        retry_policy: BuildRetryPolicy,
        settings: BackendSettings,
    ) -> BuildWorkerHandler:
        return BuildWorkerHandler(
            queue,
            source,
            builder,
            retry_policy,
            execution_timeout_seconds=settings.build_execution_timeout_seconds,
        )

    @provide(scope=Scope.REQUEST)
    def customer_workflow_build_worker(
        self,
        queue: BuildExecutionQueue,
        provider: CustomerWorkflowBuildProvider,
    ) -> CustomerWorkflowBuildWorker:
        return CustomerWorkflowBuildWorker(queue, provider)

    @provide(scope=Scope.REQUEST)
    def deployment_worker_handler(
        self,
        queue: DeploymentExecutionQueue,
        provider: ContainerDeploymentProvider | None,
        effect_guard: DeploymentEffectGuard,
        retry_policy: DeploymentRetryPolicy,
        runtime_environment: DeploymentRuntimeEnvironmentReader,
    ) -> DeploymentWorkerHandler:
        return DeploymentWorkerHandler(
            queue, provider, retry_policy, effect_guard, runtime_environment
        )

    @provide(scope=Scope.REQUEST)
    def customer_workflow_deployment_worker(
        self,
        queue: DeploymentExecutionQueue,
        provider: CustomerWorkflowDeploymentProvider,
    ) -> CustomerWorkflowDeploymentWorker:
        return CustomerWorkflowDeploymentWorker(queue, provider)

    @provide(scope=Scope.REQUEST)
    def source_preparation_worker(
        self,
        queue: SourcePreparationExecutionQueue,
        github: GitHubSourceProvider,
    ) -> ProcessSourcePreparationHandler:
        return ProcessSourcePreparationHandler(queue, github, ZipSourceArchiveInspector())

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
            required = (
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
            if any(value is None for value in required):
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
                    allowed_peer_security_group_ids=(
                        settings.ec2_vm_allowed_peer_security_group_ids
                    ),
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
    def resource_worker_handler(
        self,
        queue: ProvisioningQueue | None,
        providers: dict[str, DatabaseProvider | ComputeProvider],
        engine: AsyncEngine,
        retry_policy: OperationRetryPolicy,
        credential_generator: DatabaseCredentialGenerator,
    ) -> ResourceWorkerHandler | None:
        if queue is None or not providers:
            return None
        return ResourceWorkerHandler(
            queue,
            providers,
            PostgresResourceEffectGuard(engine),
            retry_policy,
            credential_generator,
        )

    @provide(scope=Scope.REQUEST)
    def resource_reconciliation_handler(
        self,
        queue: ProvisioningQueue | None,
        providers: dict[str, DatabaseProvider | ComputeProvider],
        settings: BackendSettings,
    ) -> ReconcileResourceProvidersHandler | None:
        if queue is None or not providers:
            return None
        if settings.installation_id is None:
            raise RuntimeError("Enabled resource provisioning requires a platform installation ID")
        return ReconcileResourceProvidersHandler(
            queue,
            providers,
            settings.installation_id,
        )

    @provide(scope=Scope.REQUEST)
    def resource_expiration_handler(
        self,
        queue: ProvisioningQueue | None,
        providers: dict[str, DatabaseProvider | ComputeProvider],
    ) -> ExpireResourceLeasesHandler | None:
        if queue is None or not providers:
            return None
        return ExpireResourceLeasesHandler(queue)


class WorkerExecutionProvider(Provider):
    """Compose application use cases and short worker transaction boundaries."""

    @provide(scope=Scope.APP, provides=PreviewCleanupExecution)
    def preview_cleanup_execution(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> PreviewCleanupExecution:
        return SQLAlchemyPreviewCleanupExecution(sessions)

    @provide(scope=Scope.REQUEST)
    def expire_environment_instances_handler(
        self, execution: PreviewCleanupExecution
    ) -> ExpireEnvironmentInstancesHandler:
        return ExpireEnvironmentInstancesHandler(execution)

    @provide(scope=Scope.REQUEST)
    def cleanup_pull_request_previews_handler(
        self, execution: PreviewCleanupExecution
    ) -> CleanupPullRequestPreviewsHandler:
        return CleanupPullRequestPreviewsHandler(execution)

    @provide(scope=Scope.REQUEST)
    def sweep_closed_pull_request_previews_handler(
        self,
        execution: PreviewCleanupExecution,
        github: GitHubRepositoryReader,
    ) -> SweepClosedPullRequestPreviewsHandler:
        return SweepClosedPullRequestPreviewsHandler(execution, github)

    @provide(scope=Scope.REQUEST)
    async def preview_deployment_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
        target: InfrastructureTarget,
    ) -> AsyncIterator[ProcessPreviewDeploymentHandler]:
        async with sessions() as session, session.begin():
            yield ProcessPreviewDeploymentHandler(
                builds=SQLAlchemyBuildRepository(session),
                deployments=SQLAlchemyDeploymentRepository(session),
                environments=SQLAlchemyEnvironmentInstanceRepository(session),
                outbox=SQLAlchemyTransactionalOutbox(session),
                target=target,
            )

    @provide(scope=Scope.REQUEST)
    async def recover_preview_deployments_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
        recovery: OutboxRecovery,
    ) -> AsyncIterator[RecoverPreviewDeploymentsHandler]:
        async with sessions() as session, session.begin():
            yield RecoverPreviewDeploymentsHandler(
                SQLAlchemyEnvironmentInstanceRepository(session), recovery
            )


class InfrastructureWorkerProvider(Provider):
    """Infrastructure-provider adapters and durable execution handlers."""

    @provide(scope=Scope.APP, provides=VpsVerificationProvider)
    def vps_verifier(self) -> VpsVerificationProvider:
        return OpenSshVpsVerifier()

    @provide(scope=Scope.REQUEST)
    def verification_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: InfrastructureWorkerSettings,
        verifier: VpsVerificationProvider,
    ) -> ProcessServerVerificationHandler | None:
        if not settings.customer_server_execution_enabled:
            return None
        if (
            settings.customer_server_credential_key is None
            or settings.customer_server_credential_key_id is None
        ):
            raise RuntimeError("Enabled customer server execution has no credential key")
        cipher = FernetServerCredentialCipher(
            settings.customer_server_credential_key.get_secret_value(),
            settings.customer_server_credential_key_id,
        )
        return ProcessServerVerificationHandler(
            SQLAlchemyServerVerificationExecution(sessions),
            cipher,
            verifier,
        )

    @provide(scope=Scope.APP, provides=ServerConfigurator)
    def server_configurator(self, settings: InfrastructureWorkerSettings) -> ServerConfigurator:
        return AnsibleCustomerVpsConfigurator(settings.customer_vps_playbook_path)

    @provide(scope=Scope.REQUEST)
    def configuration_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: InfrastructureWorkerSettings,
        configurator: ServerConfigurator,
    ) -> ProcessServerConfigurationHandler | None:
        if not settings.customer_server_execution_enabled:
            return None
        if (
            settings.customer_server_credential_key is None
            or settings.customer_server_credential_key_id is None
        ):
            raise RuntimeError("Enabled customer server execution has no credential key")
        cipher = FernetServerCredentialCipher(
            settings.customer_server_credential_key.get_secret_value(),
            settings.customer_server_credential_key_id,
        )
        return ProcessServerConfigurationHandler(
            SQLAlchemyServerConfigurationExecution(sessions),
            cipher,
            configurator,
        )

    @provide(scope=Scope.APP, provides=TerraformExecutor)
    def terraform_executor(self, settings: InfrastructureWorkerSettings) -> TerraformExecutor:
        return AwsTerraformExecutor(
            terraform_binary=str(settings.terraform_binary_path),
            blueprint_directory=settings.terraform_blueprint_path,
        )

    @provide(scope=Scope.REQUEST)
    def terraform_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
        executor: TerraformExecutor,
        settings: InfrastructureWorkerSettings,
    ) -> ProcessTerraformRunHandler | None:
        if not settings.terraform_execution_enabled:
            return None
        return ProcessTerraformRunHandler(SQLAlchemyTerraformExecution(sessions), executor)
