"""Minimal composition root for customer VPS verification execution."""

from dishka import AsyncContainer, Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.infrastructure.servers.process_configuration import (
    ProcessServerConfigurationHandler,
)
from hub.application.infrastructure.servers.process_verification import (
    ProcessServerVerificationHandler,
)
from hub.application.infrastructure.terraform.process import ProcessTerraformRunHandler
from hub.application.interfaces.infrastructure import (
    ServerConfigurator,
    TerraformExecutor,
    VpsVerificationProvider,
)
from hub.infra.infrastructure.openssh import AnsibleCustomerVpsConfigurator, OpenSshVpsVerifier
from hub.infra.infrastructure.terraform_executor import AwsTerraformExecutor
from hub.infra.persistence.execution.infrastructure import (
    SQLAlchemyServerConfigurationExecution,
    SQLAlchemyServerVerificationExecution,
    SQLAlchemyTerraformExecution,
)
from hub.infra.security.server_credentials import FernetServerCredentialCipher
from identity.infra.persistence.models import user as _identity_user_models
from shared.db.providers import ExternalDatabase
from shared.db.settings import DatabaseSettings
from worker.composition import make_execution_container
from worker.infrastructure_settings import InfrastructureWorkerSettings


class InfrastructureWorkerProvider(Provider):
    def __init__(self) -> None:
        super().__init__(scope=Scope.APP)

    @provide(scope=Scope.APP, provides=VpsVerificationProvider)
    def vps_verifier(self) -> VpsVerificationProvider:
        return OpenSshVpsVerifier()

    @provide(scope=Scope.APP)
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

    @provide(scope=Scope.APP)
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

    @provide(scope=Scope.APP)
    def terraform_handler(
        self,
        sessions: async_sessionmaker[AsyncSession],
        executor: TerraformExecutor,
        settings: InfrastructureWorkerSettings,
    ) -> ProcessTerraformRunHandler | None:
        if not settings.terraform_execution_enabled:
            return None
        return ProcessTerraformRunHandler(SQLAlchemyTerraformExecution(sessions), executor)


def make_infrastructure_worker_container() -> AsyncContainer:
    # Hub infrastructure rows also reference Identity's users table.
    _ = _identity_user_models
    context: dict[type[object], object] = {
        DatabaseSettings: DatabaseSettings(),  # type: ignore[call-arg]
        InfrastructureWorkerSettings: InfrastructureWorkerSettings(),
        ExternalDatabase: ExternalDatabase(),
    }
    return make_execution_container((InfrastructureWorkerProvider(),), context)


async def validate_infrastructure_worker(container: AsyncContainer) -> None:
    settings = await container.get(InfrastructureWorkerSettings)
    verification_handler = await container.get(ProcessServerVerificationHandler | None)
    configuration_handler = await container.get(ProcessServerConfigurationHandler | None)
    handler = await container.get(ProcessTerraformRunHandler | None)
    if settings.customer_server_execution_enabled and (
        verification_handler is None or configuration_handler is None
    ):
        raise RuntimeError("Customer server execution was enabled but has no handler")
    if settings.terraform_execution_enabled and handler is None:
        raise RuntimeError("Customer Terraform execution was enabled but has no handler")
