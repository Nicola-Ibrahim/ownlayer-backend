"""Short transaction operations for Worker-owned hosting execution."""

from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from hub.domain.infrastructure.server import CustomerServerStatus, CustomerVps, VpsInspection
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.projects.project import Project, ProjectName
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.domain.source_control.source_preparation import SourcePreparationStatus
from shared.infra.persistence.hub.delivery.mapping import specification_from_data
from shared.infra.persistence.hub.infrastructure.models import (
    CustomerVpsRow,
    ServerConfigurationOperationRow,
)
from shared.infra.persistence.hub.onboarding.mapping import onboarding_from_row, onboarding_values
from shared.infra.persistence.hub.onboarding.models import ProjectOnboardingRow
from shared.infra.persistence.hub.projects.models import ProjectEnvironmentRow, ProjectRow
from shared.infra.persistence.hub.services.models import ServiceRow
from shared.infra.persistence.hub.source_control.models import (
    RepositoryRow,
    SourceControlConnectionRow,
)
from shared.infra.persistence.hub.source_control.preparation_mapping import (
    source_preparation_from_row,
)
from shared.infra.persistence.hub.source_control.preparation_models import SourcePreparationRow
from worker.jobs.hosting.contracts import (
    HostingConfigurationPublicationContext,
    HostingDeliveryConfigurationContext,
    HostingDeliveryContext,
    HostingDeliveryExecution,
    HostingServerConfiguration,
)


class SQLAlchemyHostingDeliveryExecution(HostingDeliveryExecution):
    """Load provider input detached from the DB and persist onboarding transitions atomically."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def load_disconnection(
        self, *, project_id: UUID, revision: int
    ) -> HostingDeliveryContext | None:
        async with self._sessions() as session:
            onboarding = await session.scalar(
                select(ProjectOnboardingRow).where(
                    ProjectOnboardingRow.project_id == project_id,
                    ProjectOnboardingRow.revision == revision,
                    ProjectOnboardingRow.stage
                    == ProjectOnboardingStage.DELIVERY_DISCONNECTING.value,
                )
            )
            if onboarding is None or onboarding.service_id is None:
                return None
            service = await session.scalar(
                select(ServiceRow).where(
                    ServiceRow.project_id == project_id,
                    ServiceRow.id == onboarding.service_id,
                )
            )
            if service is None:
                return None
            repository_row = await session.scalar(
                select(RepositoryRow).where(
                    RepositoryRow.project_id == project_id,
                    RepositoryRow.id == service.repository_id,
                )
            )
            if repository_row is None:
                return None
            connection_row = await session.scalar(
                select(SourceControlConnectionRow).where(
                    SourceControlConnectionRow.project_id == project_id,
                    SourceControlConnectionRow.id == repository_row.connector_id,
                )
            )
            if connection_row is None:
                return None
            return HostingDeliveryContext(
                repository=ConnectedRepository(
                    id=repository_row.id,
                    project_id=repository_row.project_id,
                    connection_id=repository_row.connector_id,
                    provider=SourceControlProvider(repository_row.provider),
                    provider_repository_id=repository_row.provider_repository_id,
                    slug=RepositorySlug(repository_row.slug),
                    web_url=repository_row.web_url,
                    default_branch=repository_row.default_branch,
                    connected=repository_row.connected,
                ),
                connection=SourceControlConnection(
                    id=connection_row.id,
                    project_id=connection_row.project_id,
                    provider=SourceControlProvider(connection_row.provider),
                    account_login=connection_row.account_login,
                    connected_by=connection_row.connected_by,
                    connected=connection_row.connected,
                    installation_id=connection_row.installation_id,
                    account_id=connection_row.account_id,
                    github_user_id=connection_row.github_user_id,
                    github_user_login=connection_row.github_user_login,
                ),
            )

    async def load_configuration_publication(
        self, *, project_id: UUID, revision: int
    ) -> HostingConfigurationPublicationContext | None:
        async with self._sessions() as session:
            onboarding_row = await self._operation_row(
                session,
                project_id,
                revision,
                ProjectOnboardingStage.CONFIGURATION_PUBLISHING,
            )
            if onboarding_row is None or onboarding_row.service_id is None:
                return None
            onboarding = onboarding_from_row(onboarding_row)
            project = await self._project(session, project_id)
            service_row = await session.scalar(
                select(ServiceRow).where(
                    ServiceRow.project_id == project_id,
                    ServiceRow.id == onboarding_row.service_id,
                )
            )
            if project is None or service_row is None:
                return None
            service = Service(
                id=service_row.id,
                project_id=service_row.project_id,
                source_repository_id=service_row.repository_id,
                configuration_revision=service_row.configuration_revision,
                specification=specification_from_data(service_row.specification),
            )
            repository_row = await session.scalar(
                select(RepositoryRow).where(
                    RepositoryRow.project_id == project_id,
                    RepositoryRow.id == service.source_repository_id,
                )
            )
            if repository_row is None:
                return None
            connection_row = await session.scalar(
                select(SourceControlConnectionRow).where(
                    SourceControlConnectionRow.project_id == project_id,
                    SourceControlConnectionRow.id == repository_row.connector_id,
                )
            )
            preparation_row = (
                None
                if onboarding.source_preparation_id is None
                else await session.scalar(
                    select(SourcePreparationRow).where(
                        SourcePreparationRow.project_id == project_id,
                        SourcePreparationRow.id == onboarding.source_preparation_id,
                    )
                )
            )
            if connection_row is None or preparation_row is None:
                return None
            inspection = source_preparation_from_row(preparation_row)
            if (
                inspection.status is not SourcePreparationStatus.SUCCEEDED
                or inspection.result is None
            ):
                return None
            return HostingConfigurationPublicationContext(
                onboarding=onboarding,
                project=project,
                service=service,
                repository=self._repository(repository_row),
                connection=self._connection(connection_row),
                source_inspection=inspection.result,
            )

    async def load_delivery_configuration(
        self, *, project_id: UUID, revision: int
    ) -> HostingDeliveryConfigurationContext | None:
        async with self._sessions() as session:
            row = await self._operation_row(
                session,
                project_id,
                revision,
                ProjectOnboardingStage.DELIVERY_CONFIGURING,
            )
            if row is None or row.service_id is None:
                return None
            onboarding = onboarding_from_row(row)
            if onboarding.parameters is None:
                return None
            project = await self._project(session, project_id)
            service = await session.scalar(
                select(ServiceRow).where(
                    ServiceRow.project_id == project_id,
                    ServiceRow.id == onboarding.parameters.service_id,
                )
            )
            if project is None or service is None:
                return None
            repository_row = await session.scalar(
                select(RepositoryRow).where(
                    RepositoryRow.project_id == project_id,
                    RepositoryRow.id == service.repository_id,
                )
            )
            if repository_row is None:
                return None
            connection_row = await session.scalar(
                select(SourceControlConnectionRow).where(
                    SourceControlConnectionRow.project_id == project_id,
                    SourceControlConnectionRow.id == repository_row.connector_id,
                )
            )
            if connection_row is None:
                return None
            resolved: list[HostingServerConfiguration] = []
            for server_id in (
                onboarding.parameters.development_server_id,
                onboarding.parameters.production_server_id,
            ):
                server_row = await session.scalar(
                    select(CustomerVpsRow).where(
                        CustomerVpsRow.organization_id == project.organization_id,
                        CustomerVpsRow.id == server_id,
                    )
                )
                if server_row is None:
                    return None
                operation = await session.scalar(
                    select(ServerConfigurationOperationRow)
                    .where(
                        ServerConfigurationOperationRow.organization_id == project.organization_id,
                        ServerConfigurationOperationRow.server_id == server_id,
                    )
                    .order_by(ServerConfigurationOperationRow.created_at.desc())
                    .limit(1)
                )
                resolved.append(
                    HostingServerConfiguration(
                        server=self._server(server_row),
                        credential_ciphertext=server_row.credential_ciphertext,
                        credential_key_id=server_row.credential_key_id,
                        status=(
                            None
                            if operation is None
                            else ServerConfigurationStatus(operation.status)
                        ),
                    )
                )
            return HostingDeliveryConfigurationContext(
                onboarding=onboarding,
                project=project,
                repository=self._repository(repository_row),
                connection=self._connection(connection_row),
                servers=(resolved[0], resolved[1]),
            )

    async def complete_configuration_publication(
        self,
        *,
        project_id: UUID,
        revision: int,
        pull_request_number: int,
        branch: str,
        pull_request_url: str,
        head_commit_sha: str,
    ) -> bool:
        return await self._transition(
            project_id,
            revision,
            ProjectOnboardingStage.CONFIGURATION_PUBLISHING,
            lambda onboarding: onboarding.propose_configuration(
                pull_request_number=pull_request_number,
                branch=branch,
                pull_request_url=pull_request_url,
                head_commit_sha=head_commit_sha,
            ),
        )

    async def fail_configuration_publication(
        self, *, project_id: UUID, revision: int, code: str
    ) -> None:
        await self._transition(
            project_id,
            revision,
            ProjectOnboardingStage.CONFIGURATION_PUBLISHING,
            lambda onboarding: onboarding.fail_configuration_publication(error_code=code),
        )

    async def complete_delivery_configuration(self, *, project_id: UUID, revision: int) -> bool:
        return await self._transition(
            project_id,
            revision,
            ProjectOnboardingStage.DELIVERY_CONFIGURING,
            lambda onboarding: onboarding.complete_delivery_configuration(),
        )

    async def fail_delivery_configuration(
        self, *, project_id: UUID, revision: int, code: str
    ) -> None:
        await self._transition(
            project_id,
            revision,
            ProjectOnboardingStage.DELIVERY_CONFIGURING,
            lambda onboarding: onboarding.fail_delivery_configuration(error_code=code),
        )

    async def complete_disconnection(self, *, project_id: UUID, revision: int) -> bool:
        return await self._transition(
            project_id,
            revision,
            ProjectOnboardingStage.DELIVERY_DISCONNECTING,
            lambda onboarding: onboarding.complete_delivery_disconnect(),
        )

    async def fail_disconnection(self, *, project_id: UUID, revision: int, code: str) -> None:
        await self._transition(
            project_id,
            revision,
            ProjectOnboardingStage.DELIVERY_DISCONNECTING,
            lambda onboarding: onboarding.fail_delivery_disconnect(error_code=code),
        )

    async def _transition(
        self,
        project_id: UUID,
        revision: int,
        stage: ProjectOnboardingStage,
        update_onboarding: Callable[[ProjectOnboarding], ProjectOnboarding],
    ) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(ProjectOnboardingRow)
                .where(
                    ProjectOnboardingRow.project_id == project_id,
                    ProjectOnboardingRow.revision == revision,
                    ProjectOnboardingRow.stage == stage.value,
                )
                .with_for_update()
            )
            if row is None:
                return False
            onboarding = onboarding_from_row(row)
            updated = update_onboarding(onboarding)
            for name, value in onboarding_values(updated).items():
                setattr(row, name, value)
            return True

    @staticmethod
    async def _operation_row(
        session: AsyncSession,
        project_id: UUID,
        revision: int,
        stage: ProjectOnboardingStage,
    ) -> ProjectOnboardingRow | None:
        row: ProjectOnboardingRow | None = await session.scalar(
            select(ProjectOnboardingRow).where(
                ProjectOnboardingRow.project_id == project_id,
                ProjectOnboardingRow.revision == revision,
                ProjectOnboardingRow.stage == stage.value,
            )
        )
        return row

    @staticmethod
    async def _project(session: AsyncSession, project_id: UUID) -> Project | None:
        row = await session.scalar(select(ProjectRow).where(ProjectRow.id == project_id))
        if row is None:
            return None
        environments = await session.scalars(
            select(ProjectEnvironmentRow)
            .where(ProjectEnvironmentRow.project_id == project_id)
            .order_by(ProjectEnvironmentRow.name, ProjectEnvironmentRow.id)
        )
        return Project(
            row.id,
            row.organization_id,
            ProjectName(row.name),
            tuple(
                Environment(
                    item.id,
                    row.id,
                    EnvironmentName(item.name),
                    item.maximum_lifetime_seconds,
                    EnvironmentLifetime(item.lifetime),
                    item.customer_server_id,
                    EnvironmentDomain(item.domain) if item.domain is not None else None,
                )
                for item in environments
            ),
        )

    @staticmethod
    def _repository(row: RepositoryRow) -> ConnectedRepository:
        return ConnectedRepository(
            id=row.id,
            project_id=row.project_id,
            connection_id=row.connector_id,
            provider=SourceControlProvider(row.provider),
            provider_repository_id=row.provider_repository_id,
            slug=RepositorySlug(row.slug),
            web_url=row.web_url,
            default_branch=row.default_branch,
            connected=row.connected,
        )

    @staticmethod
    def _connection(row: SourceControlConnectionRow) -> SourceControlConnection:
        return SourceControlConnection(
            id=row.id,
            project_id=row.project_id,
            provider=SourceControlProvider(row.provider),
            account_login=row.account_login,
            connected_by=row.connected_by,
            connected=row.connected,
            installation_id=row.installation_id,
            account_id=row.account_id,
            github_user_id=row.github_user_id,
            github_user_login=row.github_user_login,
        )

    @staticmethod
    def _server(row: CustomerVpsRow) -> CustomerVps:
        inspection = (
            None
            if row.inspection is None
            else VpsInspection(**cast(dict[str, Any], row.inspection))
        )
        return CustomerVps(
            id=row.id,
            organization_id=row.organization_id,
            name=row.name,
            hostname=row.hostname,
            port=row.port,
            username=row.username,
            host_key_fingerprint=row.host_key_fingerprint,
            status=CustomerServerStatus(row.status),
            version=row.version,
            created_at=row.created_at,
            verified_at=row.verified_at,
            inspection=inspection,
        )
