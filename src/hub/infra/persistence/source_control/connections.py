from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.interfaces.source_control import (
    GitHubAuthorizationAttemptStore,
    GitHubAuthorizationPersistence,
    GitHubConnectionAttempt,
    RepositoryProviderContext,
    SourceControlConnectionRepository,
    SourceControlQueries,
)
from hub.application.source_control.connections.authorization_attempts import (
    invalid_github_state,
    load_github_attempt,
)
from hub.application.source_control.connections.list_source_control_connections import (
    ListSourceControlConnectionsResult,
    SourceControlConnectionDetails,
)
from hub.application.source_control.repositories.get_repository import GetRepositoryResult
from hub.application.source_control.repositories.list_repositories import (
    ListedRepositoryResult,
    ListRepositoriesResult,
)
from hub.application.source_control.repositories.list_repository_members import (
    ListRepositoryMembersResult,
    RepositoryMemberResult,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from identity.contracts import AuthenticatedPrincipal
from shared.application.interfaces.unit_of_work import UnitOfWork
from shared.db.unit_of_work import SQLAlchemyUnitOfWork
from shared.infra.persistence.hub.source_control.models import (
    GitHubConnectionAttemptRow,
    RepositoryAccessRow,
    RepositoryRow,
    SourceControlConnectionRow,
)


class SQLAlchemySourceControlConnectionRepository(SourceControlConnectionRepository):
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def connect_source_control(
        self, *, integration: SourceControlConnection, now: datetime
    ) -> bool:
        row = await self.session.scalar(
            select(SourceControlConnectionRow)
            .where(
                SourceControlConnectionRow.id == integration.id,
                SourceControlConnectionRow.project_id == integration.project_id,
            )
            .with_for_update()
        )
        if row is None:
            try:
                async with self.session.begin_nested():
                    result = await self.session.execute(
                        insert(SourceControlConnectionRow).values(
                            id=integration.id,
                            project_id=integration.project_id,
                            provider=integration.provider.value,
                            account_login=integration.account_login,
                            installation_id=integration.installation_id,
                            account_id=integration.account_id,
                            github_user_id=integration.github_user_id,
                            github_user_login=integration.github_user_login,
                            connected_by=integration.connected_by,
                            connected=integration.connected,
                            created_at=now,
                        )
                    )
            except IntegrityError as error:
                diagnostic = getattr(error.orig, "diag", None)
                if getattr(diagnostic, "constraint_name", None) in {
                    "uq_project_connector_account_id",
                    "uq_project_connector_installation",
                }:
                    return False
                raise
            return bool(result.rowcount == 1)  # type: ignore[attr-defined]
        if (
            row.connected
            or row.provider != integration.provider.value
            or (row.account_id is not None and row.account_id != integration.account_id)
        ):
            return False
        result = await self.session.execute(
            update(SourceControlConnectionRow)
            .where(
                SourceControlConnectionRow.id == integration.id,
                SourceControlConnectionRow.project_id == integration.project_id,
                SourceControlConnectionRow.connected.is_(False),
                SourceControlConnectionRow.provider == integration.provider.value,
                or_(
                    SourceControlConnectionRow.account_id.is_(None),
                    SourceControlConnectionRow.account_id == integration.account_id,
                ),
            )
            .values(
                account_login=integration.account_login,
                installation_id=integration.installation_id,
                account_id=integration.account_id,
                github_user_id=integration.github_user_id,
                github_user_login=integration.github_user_login,
                connected_by=integration.connected_by,
                connected=integration.connected,
                created_at=now,
            )
        )
        return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    async def disconnect_source_control(self, integration: SourceControlConnection) -> bool:
        result = await self.session.execute(
            update(SourceControlConnectionRow)
            .where(
                SourceControlConnectionRow.id == integration.id,
                SourceControlConnectionRow.project_id == integration.project_id,
                SourceControlConnectionRow.connected.is_(True),
            )
            .values(
                connected=integration.connected,
                installation_id=None,
            )
        )
        return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    async def get_source_control_connection(
        self, *, project_id: UUID, connector_id: UUID, for_update: bool = False
    ) -> SourceControlConnection | None:
        statement = select(SourceControlConnectionRow).where(
            SourceControlConnectionRow.id == connector_id,
            SourceControlConnectionRow.project_id == project_id,
        )
        if for_update:
            statement = statement.with_for_update()
        row = await self.session.scalar(statement)
        if row is None:
            return None
        return self._connection_from_row(row)

    @staticmethod
    def _connection_from_row(row: SourceControlConnectionRow) -> SourceControlConnection:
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

    async def get_connection_by_account(
        self, *, project_id: UUID, provider: str, account_id: int, account_login: str
    ) -> SourceControlConnection | None:
        row = await self.session.scalar(
            select(SourceControlConnectionRow)
            .where(
                SourceControlConnectionRow.project_id == project_id,
                SourceControlConnectionRow.provider == provider,
                or_(
                    SourceControlConnectionRow.account_id == account_id,
                    and_(
                        SourceControlConnectionRow.account_id.is_(None),
                        SourceControlConnectionRow.account_login == account_login,
                    ),
                ),
            )
            .with_for_update()
        )
        if row is None:
            return None
        return self._connection_from_row(row)


class SQLAlchemyGitHubAuthorizationAttemptStore(GitHubAuthorizationAttemptStore):
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add_connection_attempt(self, attempt: GitHubConnectionAttempt) -> None:
        self.session.add(
            GitHubConnectionAttemptRow(
                **{
                    "state_digest": attempt.state_digest,
                    "project_id": attempt.project_id,
                    "user_id": attempt.user_id,
                    "session_id": attempt.session_id,
                    "pkce_challenge": attempt.pkce_challenge,
                    "status": attempt.status,
                    "expires_at": attempt.expires_at,
                }
            )
        )

    async def get_connection_attempt(self, state_digest: str) -> GitHubConnectionAttempt | None:
        row = await self.session.scalar(
            select(GitHubConnectionAttemptRow)
            .where(GitHubConnectionAttemptRow.state_digest == state_digest)
            .with_for_update()
        )
        if row is None:
            return None
        return GitHubConnectionAttempt(
            state_digest=row.state_digest,
            project_id=row.project_id,
            user_id=row.user_id,
            session_id=row.session_id,
            pkce_challenge=row.pkce_challenge,
            status=row.status,  # type: ignore[arg-type]
            expires_at=row.expires_at,
            installation_id=row.installation_id,
            account_id=row.account_id,
            account_login=row.account_login,
        )

    async def update_connection_attempt(self, attempt: GitHubConnectionAttempt) -> None:
        await self.session.execute(
            update(GitHubConnectionAttemptRow)
            .where(GitHubConnectionAttemptRow.state_digest == attempt.state_digest)
            .values(
                status=attempt.status,
                installation_id=attempt.installation_id,
                account_id=attempt.account_id,
                account_login=attempt.account_login,
            )
        )

    async def complete_connection_attempt(self, state_digest: str) -> None:
        await self.session.execute(
            delete(GitHubConnectionAttemptRow).where(
                GitHubConnectionAttemptRow.state_digest == state_digest
            )
        )


class SQLAlchemyGitHubAuthorizationPersistence(GitHubAuthorizationPersistence):
    """Own short database transactions around each OAuth state transition."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def load_attempt(
        self,
        principal: AuthenticatedPrincipal,
        *,
        project_id: UUID,
        state: str,
        now: datetime,
    ) -> GitHubConnectionAttempt:
        async def read(session: AsyncSession) -> GitHubConnectionAttempt:
            attempts = SQLAlchemyGitHubAuthorizationAttemptStore(session)
            return await load_github_attempt(
                attempts, principal, project_id=project_id, state=state, now=now
            )

        return await self._run(read)

    async def transition_attempt(
        self,
        principal: AuthenticatedPrincipal,
        *,
        project_id: UUID,
        state: str,
        now: datetime,
        expected_status: str,
        attempt: GitHubConnectionAttempt,
    ) -> GitHubConnectionAttempt:
        async def transition(session: AsyncSession) -> GitHubConnectionAttempt:
            attempts = SQLAlchemyGitHubAuthorizationAttemptStore(session)
            current = await load_github_attempt(
                attempts, principal, project_id=project_id, state=state, now=now
            )
            if current.status != expected_status or attempt.state_digest != current.state_digest:
                raise invalid_github_state()
            await attempts.update_connection_attempt(attempt)
            return attempt

        return await self._run(transition)

    async def complete_attempt(
        self,
        principal: AuthenticatedPrincipal,
        *,
        project_id: UUID,
        state: str,
        now: datetime,
        state_digest: str,
    ) -> None:
        async def complete(session: AsyncSession) -> None:
            attempts = SQLAlchemyGitHubAuthorizationAttemptStore(session)
            current = await load_github_attempt(
                attempts, principal, project_id=project_id, state=state, now=now
            )
            if current.state_digest != state_digest:
                raise invalid_github_state()
            await attempts.complete_connection_attempt(state_digest)

        await self._run(complete)

    async def get_connection_by_account(
        self,
        *,
        project_id: UUID,
        provider: str,
        account_id: int,
        account_login: str,
    ) -> SourceControlConnection | None:
        async def read(session: AsyncSession) -> SourceControlConnection | None:
            connections = SQLAlchemySourceControlConnectionRepository(session)
            return await connections.get_connection_by_account(
                project_id=project_id,
                provider=provider,
                account_id=account_id,
                account_login=account_login,
            )

        return await self._run(read)

    async def persist_authorized_connection(
        self,
        principal: AuthenticatedPrincipal,
        *,
        project_id: UUID,
        state: str,
        now: datetime,
        integration: SourceControlConnection,
    ) -> bool:
        async def persist(session: AsyncSession) -> bool:
            attempts = SQLAlchemyGitHubAuthorizationAttemptStore(session)
            connections = SQLAlchemySourceControlConnectionRepository(session)
            current = await load_github_attempt(
                attempts, principal, project_id=project_id, state=state, now=now
            )
            if current.status != "verifying_user":
                raise invalid_github_state()
            if (
                integration.project_id != current.project_id
                or integration.connected_by != current.user_id
                or integration.installation_id != current.installation_id
                or integration.account_id != current.account_id
                or integration.account_login != current.account_login
            ):
                raise invalid_github_state()
            connected = await connections.connect_source_control(integration=integration, now=now)
            await attempts.complete_connection_attempt(current.state_digest)
            return connected

        return await self._run(persist)

    async def _run[ResponseT](
        self, operation: Callable[[AsyncSession], Awaitable[ResponseT]]
    ) -> ResponseT:
        async with self._sessions() as session:
            unit: UnitOfWork = SQLAlchemyUnitOfWork(session)
            return await unit.run(lambda: operation(session))


class SQLAlchemySourceControlQueries(SourceControlQueries):
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_repository_provider_context(
        self, *, project_id: UUID, repository_id: UUID
    ) -> RepositoryProviderContext | None:
        row = await self.session.execute(
            select(
                RepositoryRow.slug,
                RepositoryRow.connected,
                SourceControlConnectionRow.connected,
                SourceControlConnectionRow.installation_id,
            )
            .outerjoin(
                SourceControlConnectionRow,
                and_(
                    SourceControlConnectionRow.id == RepositoryRow.connector_id,
                    SourceControlConnectionRow.project_id == RepositoryRow.project_id,
                ),
            )
            .where(RepositoryRow.id == repository_id, RepositoryRow.project_id == project_id)
        )
        value = row.one_or_none()
        if value is None:
            return None
        return RepositoryProviderContext(
            repository_slug=value[0],
            repository_connected=value[1],
            connector_connected=value[2],
            installation_id=value[3],
        )

    async def list_source_control_connections(
        self,
        *,
        project_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> ListSourceControlConnectionsResult:
        statement = select(SourceControlConnectionRow).where(
            SourceControlConnectionRow.project_id == project_id
        )
        if after is not None:
            created_at, connector_id = after
            statement = statement.where(
                or_(
                    SourceControlConnectionRow.created_at > created_at,
                    and_(
                        SourceControlConnectionRow.created_at == created_at,
                        SourceControlConnectionRow.id > connector_id,
                    ),
                )
            )
        rows = tuple(
            await self.session.scalars(
                statement.order_by(
                    SourceControlConnectionRow.created_at, SourceControlConnectionRow.id
                ).limit(limit + 1)
            )
        )
        has_more = len(rows) > limit
        return ListSourceControlConnectionsResult(
            items=tuple(self._provider_integration_result(row) for row in rows[:limit]),
            has_more=has_more,
        )

    async def get_repository(
        self, *, project_id: UUID, repository_id: UUID
    ) -> GetRepositoryResult | None:
        row = await self.session.scalar(
            select(RepositoryRow).where(
                RepositoryRow.id == repository_id,
                RepositoryRow.project_id == project_id,
            )
        )
        if row is None:
            return None
        return self._repository_result(row)

    async def list_repositories(
        self,
        *,
        project_id: UUID,
        user_id: UUID,
        visibility: Literal["all", "assigned"],
        after: UUID | None,
        limit: int,
    ) -> ListRepositoriesResult:
        statement = select(RepositoryRow).where(RepositoryRow.project_id == project_id)
        if visibility == "assigned":
            statement = statement.where(
                select(RepositoryAccessRow.repository_id)
                .where(
                    RepositoryAccessRow.repository_id == RepositoryRow.id,
                    RepositoryAccessRow.user_id == user_id,
                )
                .exists()
            )
        if after is not None:
            statement = statement.where(RepositoryRow.id > after)
        rows = tuple(
            await self.session.scalars(statement.order_by(RepositoryRow.id).limit(limit + 1))
        )
        return ListRepositoriesResult(
            items=tuple(self._listed_repository_result(row) for row in rows[:limit]),
            has_more=len(rows) > limit,
        )

    @staticmethod
    def _listed_repository_result(row: RepositoryRow) -> ListedRepositoryResult:
        return ListedRepositoryResult(
            id=row.id,
            project_id=row.project_id,
            connector_id=row.connector_id,
            provider=row.provider,
            provider_repository_id=row.provider_repository_id,
            slug=row.slug,
            web_url=row.web_url,
            default_branch=row.default_branch,
            connected=row.connected,
        )

    @staticmethod
    def _repository_result(row: RepositoryRow) -> GetRepositoryResult:
        return GetRepositoryResult(
            id=row.id,
            project_id=row.project_id,
            connector_id=row.connector_id,
            provider=row.provider,
            provider_repository_id=row.provider_repository_id,
            slug=row.slug,
            web_url=row.web_url,
            default_branch=row.default_branch,
            connected=row.connected,
        )

    async def list_repository_members(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        after: UUID | None,
        limit: int,
    ) -> ListRepositoryMembersResult | None:
        exists = await self.session.scalar(
            select(RepositoryRow.id).where(
                RepositoryRow.id == repository_id,
                RepositoryRow.project_id == project_id,
            )
        )
        if exists is None:
            return None
        statement = select(RepositoryAccessRow).where(
            RepositoryAccessRow.repository_id == repository_id
        )
        if after is not None:
            statement = statement.where(RepositoryAccessRow.user_id > after)
        rows = tuple(
            await self.session.scalars(
                statement.order_by(RepositoryAccessRow.user_id).limit(limit + 1)
            )
        )
        return ListRepositoryMembersResult(
            items=tuple(
                RepositoryMemberResult(user_id=row.user_id, role=row.role) for row in rows[:limit]
            ),
            has_more=len(rows) > limit,
        )

    @staticmethod
    def _provider_integration_result(
        row: SourceControlConnectionRow,
    ) -> SourceControlConnectionDetails:
        return SourceControlConnectionDetails(
            id=row.id,
            project_id=row.project_id,
            provider=row.provider,
            account=row.account_login,
            connected_by=row.connected_by,
            connected_at=row.created_at,
            connected=row.connected,
        )
