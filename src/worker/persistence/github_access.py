"""Read detached GitHub execution context before provider network calls."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from shared.infra.persistence.hub.onboarding.models import ProjectOnboardingRow
from shared.infra.persistence.hub.projects.models import ProjectEnvironmentRow
from shared.infra.persistence.hub.source_control.models import (
    RepositoryRow,
    SourceControlConnectionRow,
)
from worker.errors import WorkerFailure
from worker.jobs.source_control.contracts import (
    GitHubDeploymentExecutionContext,
    GitHubExecutionContextReader,
    GitHubRepositoryExecutionContext,
)


class SQLAlchemyGitHubExecutionReader(GitHubExecutionContextReader):
    """Load only the provider access data needed by one detached operation."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def repository(
        self, *, project_id: UUID, repository_id: UUID
    ) -> GitHubRepositoryExecutionContext:
        async with self._sessions() as session:
            rows = await session.execute(
                select(
                    RepositoryRow.slug,
                    RepositoryRow.default_branch,
                    RepositoryRow.connected,
                    SourceControlConnectionRow.connected,
                    SourceControlConnectionRow.installation_id,
                )
                .join(
                    SourceControlConnectionRow,
                    (SourceControlConnectionRow.project_id == RepositoryRow.project_id)
                    & (SourceControlConnectionRow.id == RepositoryRow.connector_id),
                )
                .where(RepositoryRow.project_id == project_id, RepositoryRow.id == repository_id)
            )
            record = rows.one_or_none()
        if record is None:
            raise WorkerFailure(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        slug, branch, repository_connected, connection_connected, installation_id = record
        if not repository_connected:
            raise WorkerFailure(
                "repository_disconnected", "Repository is disconnected", kind="unavailable"
            )
        if not connection_connected:
            raise WorkerFailure(
                "connector_disconnected", "GitHub connector is disconnected", kind="unavailable"
            )
        if installation_id is None:
            raise WorkerFailure(
                "connector_credential_unavailable",
                "GitHub installation is unavailable",
                kind="unavailable",
            )
        return GitHubRepositoryExecutionContext(slug, branch, installation_id)

    async def deployment(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        environment_id: UUID,
    ) -> GitHubDeploymentExecutionContext:
        repository = await self.repository(project_id=project_id, repository_id=repository_id)
        async with self._sessions() as session:
            environment_row = await session.scalar(
                select(ProjectEnvironmentRow).where(
                    ProjectEnvironmentRow.project_id == project_id,
                    ProjectEnvironmentRow.id == environment_id,
                )
            )
            onboarding = await session.scalar(
                select(ProjectOnboardingRow).where(ProjectOnboardingRow.project_id == project_id)
            )
        if (
            environment_row is None
            or environment_row.lifetime != EnvironmentLifetime.PERSISTENT.value
            or environment_row.customer_server_id is None
            or environment_row.domain is None
        ):
            raise WorkerFailure(
                "deployment_environment_changed", "Deployment environment changed", kind="conflict"
            )
        if (
            onboarding is None
            or onboarding.stage != ProjectOnboardingStage.DELIVERY_CONFIGURED.value
            or onboarding.configuration_head_commit_sha is None
        ):
            raise WorkerFailure(
                "customer_delivery_not_configured",
                "Customer delivery is not configured",
                kind="conflict",
            )
        if environment_row.name not in {"development", "production"}:
            raise WorkerFailure(
                "unsupported_deployment_environment",
                "Deployment environment is unsupported",
                kind="invalid",
            )
        try:
            environment = Environment(
                id=environment_row.id,
                project_id=environment_row.project_id,
                name=EnvironmentName(environment_row.name),
                maximum_lifetime_seconds=None,
                lifetime=EnvironmentLifetime.PERSISTENT,
                customer_server_id=environment_row.customer_server_id,
                domain=EnvironmentDomain(environment_row.domain),
            )
        except DomainError as error:
            raise WorkerFailure(
                "deployment_environment_changed", "Deployment environment changed", kind="conflict"
            ) from error
        return GitHubDeploymentExecutionContext(
            slug=repository.slug,
            default_branch=repository.default_branch,
            installation_id=repository.installation_id,
            environment=environment,
            configuration_commit_sha=onboarding.configuration_head_commit_sha,
        )
