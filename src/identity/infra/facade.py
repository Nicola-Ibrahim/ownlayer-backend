"""Identity authentication, authorization, and CQRS execution boundary."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, TypeVar, cast
from uuid import UUID

from dishka import AsyncContainer, Scope

from identity.application.authentication.login import (
    LoginCommand,
    LoginHandler,
    LoginRejected,
    LoginResult,
)
from identity.application.authentication.session_validation import authenticate_session
from identity.application.interfaces.security import TokenGenerator, TokenHasher
from identity.application.interfaces.session_tokens import SessionTokenVerifier
from identity.application.interfaces.sessions import SessionRepository
from identity.application.interfaces.users import UserCredentials
from identity.application.sessions.revoke_session import RevokeSessionCommand
from identity.application.shared.errors import IdentityUnavailable
from identity.application.users.beta_invitations import (
    AcceptBetaInvitationCommand,
    AcceptBetaInvitationHandler,
    AcceptBetaInvitationResult,
)
from identity.application.users.change_password import (
    ChangePasswordCommand,
    ChangePasswordHandler,
    ChangePasswordResult,
)
from identity.application.users.complete_password_setup import (
    CompletePasswordSetupCommand,
    CompletePasswordSetupHandler,
    CompletePasswordSetupResult,
)
from identity.contracts import AuthenticatedPrincipal
from identity.contracts import IdentityFacade as IdentityFacadeContract
from identity.domain.errors import (
    AuthenticationRejected,
    IdentityValidationError,
    SessionAuthenticationRejected,
)
from identity.domain.user.username import Username
from shared.authorization.credentials import RequestCredentials, SessionCredentials
from shared.authorization.dispatch import require_authorized
from shared.authorization.interfaces import (
    AuthorizationDecisionPort,
    AuthorizationDenied,
    AuthorizationUnavailable,
)
from shared.authorization.models import AuthorizationRequest
from shared.db.errors import DatabaseFailure, DatabaseUnavailable
from shared.db.unit_of_work import SQLAlchemyUnitOfWork
from shared.mediator import Command, HandlerRegistry, Mediator, Query
from shared.result import Result

ResultT = TypeVar("ResultT")
ActionResultT = TypeVar("ActionResultT")
_SYSTEM_SUBJECT = UUID(int=0)
_EXPECTED_ERRORS = (
    AuthenticationRejected,
    SessionAuthenticationRejected,
    IdentityValidationError,
    IdentityUnavailable,
    DatabaseFailure,
    AuthorizationDenied,
    AuthorizationUnavailable,
)


class IdentityFacade(IdentityFacadeContract):
    def __init__(
        self, container: AsyncContainer, credentials: RequestCredentials, registry: HandlerRegistry
    ) -> None:
        self._container = container
        self._credentials = credentials
        self._registry = registry

    async def authenticate(
        self,
        session_token: str,
        *,
        csrf_token: str | None = None,
        csrf_required: bool = False,
        lock_session: bool = False,
    ) -> Result[AuthenticatedPrincipal]:
        """Validate a browser session for trusted cross-context use by Hub."""
        try:
            credentials = SessionCredentials(
                session_token=session_token,
                csrf_token=csrf_token,
                csrf_required=csrf_required,
                lock_session=lock_session,
            )
            principal = await self._validate_in_new_action(credentials)
            return Result.ok(principal)
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def recover_csrf(self) -> Result[str]:
        """Rotate a lost CSRF token after origin-checked, cookie-backed session validation."""
        try:
            browser_credentials = self._session_credentials()
            credentials = SessionCredentials(
                session_token=browser_credentials.session_token,
                csrf_required=False,
                lock_session=True,
            )
            claims = await self._signed_principal(credentials.session_token)
            async with self._container(
                context={AuthenticatedPrincipal: claims}, scope=Scope.ACTION
            ) as action:
                sessions = await action.get(SessionRepository)
                unit = await action.get(SQLAlchemyUnitOfWork)
                hasher = await action.get(TokenHasher)
                generator = cast(TokenGenerator, await action.get(TokenGenerator))
                authorizer = await action.get(AuthorizationDecisionPort)

                async def rotate() -> str:
                    principal = await self._validate_in_action(action, sessions, credentials)
                    await require_authorized(
                        authorizer,
                        "identity.csrf.recover",
                        AuthorizationRequest(
                            subject_id=principal.user_id,
                            action="",
                            resource_kind="session",
                            resource_id=principal.session_id,
                            owner_id=principal.user_id,
                            target_exists=True,
                        ),
                        AuthorizationDenied(),
                    )
                    raw = generator.generate()
                    await sessions.update_csrf_digest(principal.session_id, hasher.digest(raw))
                    return raw

                return Result.ok(await self._run_uow(unit, rotate))
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def execute(self, command: Command[ResultT]) -> Result[ResultT]:
        try:
            self._assert_registered(command, self._registry.commands)
            mode = command.authorization.mode
            if mode == "public":
                if isinstance(command, LoginCommand):
                    return Result.ok(cast(ResultT, await self._login(command)))
                if isinstance(command, CompletePasswordSetupCommand):
                    return Result.ok(cast(ResultT, await self._complete_password_setup(command)))
                if isinstance(command, AcceptBetaInvitationCommand):
                    return Result.ok(cast(ResultT, await self._accept_beta_invitation(command)))
                raise AuthorizationDenied()
            if mode != "protected":
                raise AuthorizationDenied()
            credentials = self._session_credentials()
            if isinstance(command, ChangePasswordCommand):
                return Result.ok(cast(ResultT, await self._change_password(command, credentials)))
            return Result.ok(cast(ResultT, await self._dispatch_protected(command, credentials)))
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def execute_internal(self, command: Command[ResultT]) -> Result[ResultT]:
        """Trusted administrative entry point; never exposed as an HTTP dependency."""
        try:
            self._assert_registered(command, self._registry.commands)
            if command.authorization.mode != "internal":
                raise AuthorizationDenied()
            async with self._container(scope=Scope.ACTION) as action:
                authorizer = await action.get(AuthorizationDecisionPort)
                unit = await action.get(SQLAlchemyUnitOfWork)
                mediator = Mediator(self._registry, action.get)

                async def run() -> ResultT:
                    await require_authorized(
                        authorizer,
                        command,
                        AuthorizationRequest(_SYSTEM_SUBJECT, "", "system", subject_type="system"),
                        AuthorizationDenied(),
                    )
                    return await mediator.execute(command)

                return Result.ok(await self._run_uow(unit, run))
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def query(self, query: Query[ResultT]) -> Result[ResultT]:
        try:
            self._assert_registered(query, self._registry.queries)
            if query.authorization.mode != "protected":
                raise AuthorizationDenied()
            return Result.ok(
                cast(ResultT, await self._dispatch_protected(query, self._session_credentials()))
            )
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def _dispatch_protected(
        self,
        command_or_query: Command[ResultT] | Query[ResultT],
        credentials: SessionCredentials,
    ) -> ActionResultT:
        claims = await self._signed_principal(credentials.session_token)
        async with self._container(
            context={AuthenticatedPrincipal: claims}, scope=Scope.ACTION
        ) as action:
            sessions = await action.get(SessionRepository)
            unit = await action.get(SQLAlchemyUnitOfWork)
            authorizer = await action.get(AuthorizationDecisionPort)
            mediator = Mediator(self._registry, action.get)

            async def run() -> ActionResultT:
                principal = await self._validate_in_action(action, sessions, credentials)
                resource_id = principal.session_id
                owner_id: UUID | None = principal.user_id
                target_exists = True
                if isinstance(command_or_query, RevokeSessionCommand):
                    resource_id = command_or_query.session_id
                    owner_id, target_exists = await sessions.session_authority(resource_id)
                await require_authorized(
                    authorizer,
                    command_or_query,
                    AuthorizationRequest(
                        subject_id=principal.user_id,
                        action="",
                        resource_kind="identity",
                        resource_id=resource_id,
                        owner_id=owner_id,
                        target_exists=target_exists,
                    ),
                    AuthorizationDenied(),
                )
                return await mediator.dispatch(
                    cast(Command[ActionResultT] | Query[ActionResultT], command_or_query)
                )

            return await self._run_uow(unit, run)

    async def _validate_in_new_action(
        self, credentials: SessionCredentials
    ) -> AuthenticatedPrincipal:
        claims = await self._signed_principal(credentials.session_token)
        async with self._container(
            context={AuthenticatedPrincipal: claims}, scope=Scope.ACTION
        ) as action:
            sessions = await action.get(SessionRepository)
            unit = await action.get(SQLAlchemyUnitOfWork)
            return await self._run_uow(
                unit, lambda: self._validate_in_action(action, sessions, credentials)
            )

    async def _validate_in_action(
        self,
        action: AsyncContainer,
        sessions: SessionRepository,
        credentials: SessionCredentials,
    ) -> AuthenticatedPrincipal:
        principal = await action.get(AuthenticatedPrincipal)
        token = credentials.session_token
        if token is None:
            raise SessionAuthenticationRejected()
        hasher = await action.get(TokenHasher)
        return await authenticate_session(
            sessions,
            hasher,
            token,
            principal.user_id,
            principal.session_id,
            csrf_required=credentials.csrf_required,
            csrf_token=credentials.csrf_token,
            lock_for_mutation=credentials.lock_session,
        )

    async def _signed_principal(self, token: str | None) -> AuthenticatedPrincipal:
        if token is None:
            raise SessionAuthenticationRejected()
        verifier = await self._container.get(SessionTokenVerifier)
        identity = verifier.principal(token)
        if identity is None:
            raise SessionAuthenticationRejected()
        user_id, session_id = identity
        if session_id is None:
            async with self._container(scope=Scope.ACTION) as action:
                sessions = await action.get(SessionRepository)
                hasher = await action.get(TokenHasher)
                unit = await action.get(SQLAlchemyUnitOfWork)
                session_id = await self._run_uow(
                    unit,
                    lambda: sessions.session_id_for_token(hasher.digest(token), user_id),
                )
            if session_id is None:
                raise SessionAuthenticationRejected()
        return AuthenticatedPrincipal(user_id, session_id)

    async def _login(self, command: LoginCommand) -> LoginResult:
        async with self._container(scope=Scope.ACTION) as action:
            handler = await action.get(LoginHandler)
            unit = await action.get(SQLAlchemyUnitOfWork)
            username = Username(command.username)
            account = await self._run_uow(unit, lambda: handler.get_credentials(username))
            prepared = await handler.verify_credentials(command, account)
        async with self._container(scope=Scope.ACTION) as action:
            handler = await action.get(LoginHandler)
            unit = await action.get(SQLAlchemyUnitOfWork)
            outcome = await self._run_uow(
                unit,
                lambda: handler.persist_attempt(Username(command.username), account, *prepared),
            )
        if isinstance(outcome, LoginRejected):
            raise SessionAuthenticationRejected()
        return outcome

    async def _change_password(
        self, command: ChangePasswordCommand, credentials: SessionCredentials
    ) -> ChangePasswordResult:
        claims = await self._signed_principal(credentials.session_token)
        async with self._container(
            context={AuthenticatedPrincipal: claims}, scope=Scope.ACTION
        ) as action:
            handler = await action.get(ChangePasswordHandler)
            unit = await action.get(SQLAlchemyUnitOfWork)
            sessions = await action.get(SessionRepository)
            authorizer = await action.get(AuthorizationDecisionPort)

            async def load_authorized_credentials() -> UserCredentials | None:
                principal = await self._validate_in_action(action, sessions, credentials)
                await self._authorize(authorizer, command, principal)
                return await handler.load_credentials()

            account = await self._run_uow(unit, load_authorized_credentials)
            prepared = await handler.prepare_password_change(command, account)
        async with self._container(
            context={AuthenticatedPrincipal: claims}, scope=Scope.ACTION
        ) as action:
            handler = await action.get(ChangePasswordHandler)
            unit = await action.get(SQLAlchemyUnitOfWork)
            sessions = await action.get(SessionRepository)
            authorizer = await action.get(AuthorizationDecisionPort)

            async def persist() -> None:
                principal = await self._validate_in_action(action, sessions, credentials)
                await self._authorize(authorizer, command, principal)
                await handler.persist_password_change(prepared)

            await self._run_uow(unit, persist)
        return ChangePasswordResult()

    @staticmethod
    async def _authorize(
        authorizer: AuthorizationDecisionPort,
        command_or_query: Command[Any] | Query[Any],
        principal: AuthenticatedPrincipal,
    ) -> None:
        await require_authorized(
            authorizer,
            command_or_query,
            AuthorizationRequest(
                subject_id=principal.user_id,
                action="",
                resource_kind="identity",
                resource_id=principal.session_id,
                owner_id=principal.user_id,
                target_exists=True,
            ),
            AuthorizationDenied(),
        )

    async def _complete_password_setup(
        self, command: CompletePasswordSetupCommand
    ) -> CompletePasswordSetupResult:
        async with self._container(scope=Scope.ACTION) as action:
            handler = await action.get(CompletePasswordSetupHandler)
            prepared = await handler.prepare(command)
            unit = await action.get(SQLAlchemyUnitOfWork)
            await self._run_uow(unit, lambda: handler.persist(command, prepared))
        return CompletePasswordSetupResult()

    async def _accept_beta_invitation(
        self, command: AcceptBetaInvitationCommand
    ) -> AcceptBetaInvitationResult:
        async with self._container(scope=Scope.ACTION) as action:
            handler = await action.get(AcceptBetaInvitationHandler)
            encoded = await handler.prepare(command)
            unit = await action.get(SQLAlchemyUnitOfWork)
            return await self._run_uow(unit, lambda: handler.persist(command, encoded))

    @staticmethod
    async def _run_uow(
        unit: SQLAlchemyUnitOfWork, action: Callable[[], Awaitable[ActionResultT]]
    ) -> ActionResultT:
        try:
            return await unit.run(action)
        except DatabaseUnavailable as error:
            raise IdentityUnavailable() from error

    def _session_credentials(self) -> SessionCredentials:
        if not isinstance(self._credentials.identity, SessionCredentials):
            raise SessionAuthenticationRejected()
        return self._credentials.identity

    @staticmethod
    def _assert_registered(
        command_or_query: object, registry: Mapping[type[Any], type[Any]]
    ) -> None:
        if type(command_or_query) not in registry:
            raise TypeError("Unsupported command or query")
