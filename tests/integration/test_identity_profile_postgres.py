"""PostgreSQL integration coverage for self-service identity profile behavior."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dishka import Provider, Scope, provide
from identity_test_facade import IntegrationIdentityFacade
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from test_browser_identity_postgres import ORIGIN, PASSWORD, PEPPER, seed_user
from test_foundation_postgres import async_engine_for, dispatch_browser

from api.composition import make_api_container
from api.settings.config import APISettings
from backend_core.authorization.contracts import (
    AuthorizationDecision,
    AuthorizationDecisionPort,
    AuthorizationRequest,
    RequestCredentials,
    SessionCredentials,
)
from backend_core.unit_of_work import UnitOfWork
from backend_settings import BackendSettings
from hub.application.projects.get_project import GetProjectQuery
from hub.infra.persistence.authorization import SQLAlchemyAuthorizationRepository
from hub.infra.persistence.organizations.models import OrganizationMembershipRow
from hub.infra.persistence.projects.memberships import SQLAlchemyProjectMembershipRepository
from hub.infra.persistence.projects.models import ProjectMembershipRow, ProjectRow
from identity.application.authentication.login import LoginCommand
from identity.application.authentication.session_validation import (
    authenticate_session,
)
from identity.application.profile.get_profile import GetProfileQuery
from identity.application.profile.update_profile import UpdateProfileCommand
from identity.application.users.accept_beta_invitation import AcceptBetaInvitationCommand
from identity.application.users.complete_password_setup import CompletePasswordSetupCommand
from identity.application.users.deactivate_user import DeactivateUserCommand
from identity.domain.errors import IdentityValidationError, SessionAuthenticationRejected
from identity.domain.session.session import Session as BrowserSession
from identity.domain.user.user import User
from identity.domain.user.username import Username
from identity.infra.facade import IdentityFacade
from identity.infra.persistence.models.session import SessionRow
from identity.infra.persistence.models.user import BetaInvitationRow, PasswordSetupRow, UserRow
from identity.infra.persistence.repositories.sessions import SQLAlchemySessionRepository
from identity.infra.persistence.repositories.users import SQLAlchemyUserRepository
from identity.infra.security.opaque_secrets import PepperedTokenHasher
from shared.db.errors import DatabaseFailure
from shared.db.settings import DatabaseSettings

pytestmark = pytest.mark.postgres


def test_cross_context_deactivation_rolls_back_hub_and_identity_changes(postgres_engine):
    user_id, project_id, _username = seed_user(postgres_engine)
    other_admin_id, _other_project_id, _other_username = seed_user(postgres_engine)
    now = datetime.now(UTC)
    session_id = uuid4()
    function_name = f"fail_session_revocation_{uuid4().hex}"
    trigger_name = f"fail_session_revocation_{uuid4().hex}"

    with Session(postgres_engine) as session, session.begin():
        organization_id = session.scalar(
            select(ProjectRow.organization_id).where(ProjectRow.id == project_id)
        )
        assert organization_id is not None
        session.add(
            OrganizationMembershipRow(
                organization_id=organization_id,
                user_id=other_admin_id,
                role="owner",
                joined_at=now,
                active=True,
            )
        )
        session.add(
            ProjectMembershipRow(
                organization_id=organization_id,
                user_id=other_admin_id,
                project_id=project_id,
                role="admin",
            )
        )
        session.add(
            SessionRow(
                id=session_id,
                user_id=user_id,
                token_digest=hashlib.sha256(uuid4().bytes).hexdigest(),
                csrf_digest=hashlib.sha256(uuid4().bytes).hexdigest(),
                security_version=1,
                created_at=now,
                last_seen_at=now,
                idle_expires_at=now + timedelta(hours=1),
                absolute_expires_at=now + timedelta(days=1),
                revoked_at=None,
            )
        )
        session.execute(
            text(
                f"CREATE FUNCTION {function_name}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION 'injected session revocation failure'; END; $$"
            )
        )
        session.execute(
            text(
                f"CREATE TRIGGER {trigger_name} BEFORE UPDATE OF revoked_at ON sessions "
                f"FOR EACH ROW EXECUTE FUNCTION {function_name}()"
            )
        )

    class AllowInternalAuthorization:
        async def evaluate(self, request: AuthorizationRequest) -> AuthorizationDecision:
            assert request.subject_type == "system"
            return AuthorizationDecision(True, policy_revision="integration-test")

    class AuthorizationOverride(Provider):
        @provide(scope=Scope.APP, override=True)
        def authorizer(self) -> AuthorizationDecisionPort:
            return AllowInternalAuthorization()

    backend_settings = BackendSettings(token_pepper=PEPPER)
    database_settings = DatabaseSettings(
        database_url="postgresql+psycopg://localhost/devops_hub_test"
    )
    api_settings = APISettings(allowed_origins=(ORIGIN,), cookie_secure=False)
    database = async_engine_for(postgres_engine)
    container = make_api_container(
        backend_settings,
        database_settings,
        api_settings=api_settings,
        engine=database,
        overrides=(AuthorizationOverride(),),
    )

    async def execute_deactivation() -> None:
        async with container() as request_scope:
            async with request_scope(scope=Scope.ACTION) as action:
                identity = await action.get(IdentityFacade)
                unit = await action.get(UnitOfWork)
                result = await unit.run(
                    lambda: identity.execute(DeactivateUserCommand(user_id=user_id))
                )
                assert result.is_fail
                assert isinstance(result.failure.error, DatabaseFailure)

    try:
        asyncio.run(execute_deactivation())
        with Session(postgres_engine) as session:
            user = session.get(UserRow, user_id)
            project_membership = session.get(ProjectMembershipRow, (user_id, project_id))
            organization_id = session.scalar(
                select(ProjectRow.organization_id).where(ProjectRow.id == project_id)
            )
            organization_membership = session.get(
                OrganizationMembershipRow, (organization_id, user_id)
            )
            browser_session = session.get(SessionRow, session_id)
            assert user is not None and user.is_active is True and user.security_version == 1
            assert project_membership is not None and project_membership.role == "admin"
            assert organization_membership is not None and organization_membership.role == "owner"
            assert browser_session is not None and browser_session.revoked_at is None
    finally:
        with Session(postgres_engine) as session, session.begin():
            session.execute(text(f"DROP TRIGGER IF EXISTS {trigger_name} ON sessions"))
            session.execute(text(f"DROP FUNCTION IF EXISTS {function_name}()"))
        asyncio.run(container.close())
        asyncio.run(database.dispose())


def test_invitation_and_password_setup_consumption_are_concurrency_safe(postgres_engine):
    backend_settings = BackendSettings(token_pepper=PEPPER)
    database_settings = DatabaseSettings(
        database_url="postgresql+psycopg://localhost/devops_hub_test"
    )
    api_settings = APISettings(allowed_origins=(ORIGIN,), cookie_secure=False)
    database = async_engine_for(postgres_engine)
    container = make_api_container(
        backend_settings, database_settings, api_settings=api_settings, engine=database
    )
    token_hasher = PepperedTokenHasher(PEPPER)
    invitation_secret = "one-time-beta-invitation-secret-123456"
    invitation_digest = token_hasher.digest(invitation_secret)
    invitation_username = f"invited-{uuid4().hex}"
    now = datetime.now(UTC)
    with Session(postgres_engine) as session, session.begin():
        session.add(
            BetaInvitationRow(
                id=uuid4(),
                username=invitation_username,
                token_digest=invitation_digest,
                created_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )

    async def execute_concurrently(command):
        async def execute_once():
            async with container() as scope:
                identity = await scope.get(IdentityFacade)
                return await identity.execute(command)

        return await asyncio.gather(execute_once(), execute_once())

    async def exercise() -> None:
        try:
            invitation_results = await execute_concurrently(
                AcceptBetaInvitationCommand(
                    secret=invitation_secret,
                    password="Strong-invitation-password-123",
                )
            )
            invitation_successes = [result for result in invitation_results if result.is_ok]
            invitation_failures = [result for result in invitation_results if result.is_fail]
            assert len(invitation_successes) == 1
            assert len(invitation_failures) == 1
            assert isinstance(invitation_failures[0].failure.error, IdentityValidationError)

            created_user_id = invitation_successes[0].value.user_id
            setup_secret = "one-time-password-setup-secret-12345"
            setup_digest = token_hasher.digest(setup_secret)
            setup_now = datetime.now(UTC)
            with Session(postgres_engine) as session, session.begin():
                session.add(
                    PasswordSetupRow(
                        id=uuid4(),
                        user_id=created_user_id,
                        digest=setup_digest,
                        created_at=setup_now,
                        expires_at=setup_now + timedelta(hours=1),
                        consumed_at=None,
                        invalidated_at=None,
                    )
                )

            setup_results = await execute_concurrently(
                CompletePasswordSetupCommand(
                    secret=setup_secret,
                    new_password="Strong-setup-password-456",
                )
            )
            setup_successes = [result for result in setup_results if result.is_ok]
            setup_failures = [result for result in setup_results if result.is_fail]
            assert len(setup_successes) == 1
            assert len(setup_failures) == 1
            assert isinstance(setup_failures[0].failure.error, IdentityValidationError)

            with Session(postgres_engine) as session:
                user = session.get(UserRow, created_user_id)
                setup = session.scalar(
                    select(PasswordSetupRow).where(PasswordSetupRow.digest == setup_digest)
                )
                assert user is not None and user.security_version == 2
                assert setup is not None and setup.consumed_at is not None
        finally:
            await container.close()
            await database.dispose()

    asyncio.run(exercise())


def test_profile_is_user_owned_and_csrf_failure_rolls_back(
    postgres_engine,
):
    first_user_id, _first_project_id, first_username = seed_user(postgres_engine)
    second_user_id, _second_project_id, second_username = seed_user(postgres_engine)
    database = async_engine_for(postgres_engine)
    backend_settings = BackendSettings(token_pepper=PEPPER)
    database_settings = DatabaseSettings(
        database_url="postgresql+psycopg://localhost/devops_hub_test"
    )
    api_settings = APISettings(allowed_origins=(ORIGIN,), cookie_secure=False)

    async def exercise() -> None:
        container = make_api_container(
            backend_settings, database_settings, api_settings=api_settings, engine=database
        )
        try:
            async with container() as scope:
                identity = await scope.get(IdentityFacade)
                credentials = await scope.get(RequestCredentials)
                first_login_result = await identity.execute(
                    LoginCommand(username=first_username, password=PASSWORD)
                )
                assert first_login_result.is_ok
                first_login = first_login_result.value
                second_login_result = await identity.execute(
                    LoginCommand(username=second_username, password=PASSWORD)
                )
                assert second_login_result.is_ok
                second_login = second_login_result.value

                first_profile = await dispatch_browser(
                    identity.query,
                    credentials,
                    SessionCredentials(first_login.session_token),
                    GetProfileQuery(),
                )
                second_profile = await dispatch_browser(
                    identity.query,
                    credentials,
                    SessionCredentials(second_login.session_token),
                    GetProfileQuery(),
                )
                assert first_profile.user_id == first_user_id
                assert first_profile.username == first_username
                assert first_profile.display_name is None
                assert second_profile.user_id == second_user_id
                assert second_profile.username == second_username
                assert second_profile.display_name is None

                changed = await dispatch_browser(
                    identity.execute,
                    credentials,
                    SessionCredentials(
                        first_login.session_token,
                        csrf_token=first_login.csrf_token,
                        csrf_required=True,
                        lock_session=True,
                    ),
                    UpdateProfileCommand(display_name="First User Display"),
                )
                assert changed.display_name == "First User Display"
                second_profile_after_change = await dispatch_browser(
                    identity.query,
                    credentials,
                    SessionCredentials(second_login.session_token),
                    GetProfileQuery(),
                )
                assert second_profile_after_change.display_name is None

                with pytest.raises(SessionAuthenticationRejected):
                    await dispatch_browser(
                        identity.execute,
                        credentials,
                        SessionCredentials(
                            first_login.session_token,
                            csrf_token="invalid-csrf",
                            csrf_required=True,
                            lock_session=True,
                        ),
                        UpdateProfileCommand(display_name="Must Roll Back"),
                    )

                session = SessionCredentials(
                    first_login.session_token,
                    csrf_token=first_login.csrf_token,
                    csrf_required=True,
                    lock_session=True,
                )
                async with database.begin() as connection:
                    await connection.execute(
                        update(SessionRow)
                        .where(SessionRow.id == first_login.principal.session_id)
                        .values(revoked_at=datetime.now(UTC))
                    )
                with pytest.raises(SessionAuthenticationRejected):
                    await dispatch_browser(
                        identity.execute,
                        credentials,
                        session,
                        UpdateProfileCommand(display_name="Must Stay Revoked"),
                    )

                fresh_login_result = await identity.execute(
                    LoginCommand(username=first_username, password=PASSWORD)
                )
                assert fresh_login_result.is_ok
                fresh_login = fresh_login_result.value
                persisted = await dispatch_browser(
                    identity.query,
                    credentials,
                    SessionCredentials(fresh_login.session_token),
                    GetProfileQuery(),
                )
                assert persisted.display_name == "First User Display"
        finally:
            await container.close()
            await database.dispose()

    asyncio.run(exercise())

    with Session(postgres_engine) as session:
        assert session.get(UserRow, first_user_id).display_name == "First User Display"
        assert session.get(UserRow, second_user_id).display_name is None


def test_password_persistence_preserves_profile_changed_after_password_preparation(
    postgres_engine,
):
    user_id, _project_id, _username = seed_user(postgres_engine)
    database = async_engine_for(postgres_engine)

    async def prepare_and_persist() -> None:
        try:
            async with AsyncSession(database) as session:
                async with session.begin():
                    snapshot = await SQLAlchemyUserRepository(session).get_for_session(user_id)
                    assert snapshot is not None
                    updated = snapshot.credentials_changed()

            with Session(postgres_engine) as session, session.begin():
                row = session.get(UserRow, user_id)
                assert row is not None
                row.display_name = "Updated during password hashing"

            async with AsyncSession(database) as session, session.begin():
                repository = SQLAlchemyUserRepository(session)
                assert await repository.save_credentials(
                    user=updated,
                    expected_version=snapshot.security_version,
                    password_hash="replacement-hash",
                )
        finally:
            await database.dispose()

    asyncio.run(prepare_and_persist())
    with Session(postgres_engine) as session:
        row = session.get(UserRow, user_id)
        assert row is not None
        assert row.display_name == "Updated during password hashing"
        assert row.password_hash == "replacement-hash"
        assert row.security_version == 2


def test_stale_concurrent_password_change_loses_security_version_compare_and_set(postgres_engine):
    user_id, _project_id, _username = seed_user(postgres_engine)
    database = async_engine_for(postgres_engine)

    async def change_twice_from_one_snapshot() -> None:
        try:
            async with AsyncSession(database) as session:
                original = await SQLAlchemyUserRepository(session).get_for_session(user_id)
                assert original is not None
                prepared = original.credentials_changed()
            async with AsyncSession(database) as session, session.begin():
                repository = SQLAlchemyUserRepository(session)
                assert await repository.save_credentials(
                    user=prepared, expected_version=1, password_hash="first-password-hash"
                )
            async with AsyncSession(database) as session, session.begin():
                repository = SQLAlchemyUserRepository(session)
                assert not await repository.save_credentials(
                    user=prepared, expected_version=1, password_hash="stale-password-hash"
                )
        finally:
            await database.dispose()

    asyncio.run(change_twice_from_one_snapshot())
    with Session(postgres_engine) as session:
        row = session.get(UserRow, user_id)
        assert row is not None
        assert row.security_version == 2
        assert row.password_hash == "first-password-hash"


def test_session_refresh_updates_are_monotonic_and_cannot_overwrite_revocation(postgres_engine):
    user_id, _project_id, _username = seed_user(postgres_engine)
    now = datetime.now(UTC)
    user = User.register(user_id, Username("session-refresh-test"), now)
    browser_session = BrowserSession.start(uuid4(), user, now)
    with Session(postgres_engine) as session, session.begin():
        session.add(
            SessionRow(
                id=browser_session.id,
                user_id=user_id,
                token_digest="a" * 64,
                csrf_digest="b" * 64,
                security_version=user.security_version,
                created_at=browser_session.created_at,
                last_seen_at=browser_session.last_seen_at,
                idle_expires_at=browser_session.expiry.idle_at,
                absolute_expires_at=browser_session.expiry.absolute_at,
            )
        )

    older_refresh = browser_session.refresh(user=user, at=now + timedelta(minutes=6))
    newer_refresh = browser_session.refresh(user=user, at=now + timedelta(minutes=12))
    database = async_engine_for(postgres_engine)

    async def persist_out_of_order() -> None:
        try:
            async with AsyncSession(database) as session, session.begin():
                await SQLAlchemySessionRepository(session, SQLAlchemyUserRepository(session)).save(
                    newer_refresh
                )
            async with AsyncSession(database) as session, session.begin():
                await SQLAlchemySessionRepository(session, SQLAlchemyUserRepository(session)).save(
                    older_refresh
                )
            async with AsyncSession(database) as session, session.begin():
                await SQLAlchemySessionRepository(
                    session, SQLAlchemyUserRepository(session)
                ).revoke_all(user_id, now + timedelta(minutes=13))
            async with AsyncSession(database) as session, session.begin():
                await SQLAlchemySessionRepository(session, SQLAlchemyUserRepository(session)).save(
                    older_refresh
                )
        finally:
            await database.dispose()

    asyncio.run(persist_out_of_order())
    with Session(postgres_engine) as session:
        persisted = session.get(SessionRow, browser_session.id)
        assert persisted is not None
        assert persisted.last_seen_at == newer_refresh.last_seen_at
        assert persisted.idle_expires_at == newer_refresh.expiry.idle_at
        assert persisted.revoked_at == now + timedelta(minutes=13)


def test_hub_authorization_and_identity_session_revalidation_share_lock_order(postgres_engine):
    user_id, project_id, _username = seed_user(postgres_engine)
    now = datetime.now(UTC)
    session_id = uuid4()
    token = "hub-session-authority-token"
    csrf = "hub-session-authority-csrf"
    hasher = PepperedTokenHasher(PEPPER)
    browser_session = BrowserSession.start(
        session_id,
        User.register(user_id, Username("session-authority"), now),
        now,
    )
    with Session(postgres_engine) as session, session.begin():
        session.add(
            SessionRow(
                id=session_id,
                user_id=user_id,
                token_digest=hasher.digest(token),
                csrf_digest=hasher.digest(csrf),
                security_version=1,
                created_at=browser_session.created_at,
                last_seen_at=browser_session.last_seen_at,
                idle_expires_at=browser_session.expiry.idle_at,
                absolute_expires_at=browser_session.expiry.absolute_at,
            )
        )
    database = async_engine_for(postgres_engine)

    async def authorize_and_revalidate() -> None:
        try:
            async with AsyncSession(database) as action_session, action_session.begin():
                identity_users = IntegrationIdentityFacade(SQLAlchemyUserRepository(action_session))
                facts = await SQLAlchemyAuthorizationRepository(
                    action_session, identity_users
                ).read(
                    subject_id=user_id,
                    operation=GetProjectQuery(project_id=project_id),
                )
                assert facts.role == "admin"

                # The Hub read must not retain a shared lock on Identity's account
                # row. Otherwise the independent exclusive check used by nested
                # authentication can block behind its own still-open ACTION.
                async with AsyncSession(database) as competing_session, competing_session.begin():
                    await competing_session.scalar(
                        select(UserRow).where(UserRow.id == user_id).with_for_update(nowait=True)
                    )

                await authenticate_session(
                    SQLAlchemySessionRepository(
                        action_session, SQLAlchemyUserRepository(action_session)
                    ),
                    hasher,
                    token,
                    user_id,
                    session_id,
                    csrf_token=csrf,
                    csrf_required=True,
                    lock_for_mutation=True,
                )
        finally:
            await database.dispose()

    asyncio.run(authorize_and_revalidate())


def test_membership_mutation_locks_identity_account_in_action_transaction(postgres_engine):
    user_id, project_id, _username = seed_user(postgres_engine)
    database = async_engine_for(postgres_engine)

    async def lock_membership_scope() -> None:
        try:
            async with AsyncSession(database) as action_session, action_session.begin():
                repository = SQLAlchemyProjectMembershipRepository(
                    action_session,
                    IntegrationIdentityFacade(SQLAlchemyUserRepository(action_session)),
                )
                state = await repository.membership_state(user_id=user_id, project_id=project_id)
                assert state.active_user

                async with (
                    AsyncSession(database) as concurrent_session,
                    concurrent_session.begin(),
                ):
                    with pytest.raises(DBAPIError):
                        await concurrent_session.scalar(
                            select(UserRow)
                            .where(UserRow.id == user_id)
                            .with_for_update(nowait=True)
                        )
        finally:
            await database.dispose()

    asyncio.run(lock_membership_scope())


def test_invalidated_password_setup_can_be_reconstructed_after_expiration(postgres_engine):
    user_id, _project_id, _username = seed_user(postgres_engine)
    now = datetime.now(UTC)
    setup_id = uuid4()
    digest = "c" * 64
    with Session(postgres_engine) as session, session.begin():
        session.add(
            PasswordSetupRow(
                id=setup_id,
                user_id=user_id,
                digest=digest,
                created_at=now - timedelta(hours=2),
                expires_at=now - timedelta(hours=1),
                consumed_at=None,
                invalidated_at=now,
            )
        )
    database = async_engine_for(postgres_engine)

    async def load_setup() -> None:
        try:
            async with AsyncSession(database) as session, session.begin():
                loaded = await SQLAlchemyUserRepository(session).load_password_setup_for_update(
                    digest
                )
                assert loaded is not None
                _user, setup = loaded
                assert setup.invalidated_at == now
                assert setup.consumed_at is None
                assert setup.consume(now=now, user=_user) is None
        finally:
            await database.dispose()

    asyncio.run(load_setup())
