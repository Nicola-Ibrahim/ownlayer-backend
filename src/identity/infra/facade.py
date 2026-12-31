"""Identity's authenticated, authorized command and query boundary."""

from collections.abc import Mapping
from typing import Any, cast, overload
from uuid import UUID

from dishka import AsyncContainer

from backend_core.authorization.contracts import (
    AuthorizationDecisionPort,
    AuthorizationDenied,
    AuthorizationUnavailable,
    RequestCredentials,
    SessionCredentials,
)
from backend_core.authorization.enforcement import require_authorized, require_internal_authorized
from backend_core.db.unit_of_work import execute_in_action
from backend_core.mediator import (
    Command,
    HandlerRegistry,
    Mediator,
    Query,
    UnsupportedCommandOrQuery,
)
from backend_core.result import Result
from identity.application.authentication.login import (
    LoginCommand,
    LoginRejectedOutcome,
    LoginResult,
)
from identity.application.authentication.session_validation import (
    resolve_signed_principal,
)
from identity.application.interfaces.security import TokenHasher
from identity.application.interfaces.session_tokens import SessionTokenVerifier
from identity.application.interfaces.sessions import SessionRepository
from identity.application.sessions.recover_csrf import RecoverCsrfCommand
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityAuthenticationRejected,
    IdentityServiceUnavailable,
    IdentitySessionAuthority,
)
from identity.contracts import (
    IdentityFacade as IdentityFacadeContract,
)
from identity.domain.errors import (
    AuthenticationRejected,
    IdentityValidationError,
    SessionAuthenticationRejected,
)
from shared.db.errors import DatabaseFailure, DatabaseUnavailable

_EXPECTED_ERRORS = (
    AuthenticationRejected,
    SessionAuthenticationRejected,
    IdentityValidationError,
    IdentityAuthenticationRejected,
    IdentityServiceUnavailable,
    DatabaseFailure,
    AuthorizationDenied,
    AuthorizationUnavailable,
    UnsupportedCommandOrQuery,
)


class IdentityFacade(IdentityFacadeContract):
    def __init__(
        self, container: AsyncContainer, credentials: RequestCredentials, registry: HandlerRegistry
    ) -> None:
        self._container = container
        self._credentials = credentials
        self._registry = registry

    async def resolve_principal(self, session_token: str) -> Result[AuthenticatedPrincipal]:
        """Resolve token claims without opening a session-validation transaction."""
        try:
            return Result.ok(await self._resolve_principal(session_token))
        except DatabaseUnavailable as error:
            unavailable = IdentityServiceUnavailable()
            unavailable.__cause__ = error
            return Result.fail(unavailable)
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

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
            principal = await self._resolve_principal(session_token)

            async def validate(action: AsyncContainer) -> AuthenticatedPrincipal:
                authority = cast(
                    IdentitySessionAuthority, await action.get(IdentitySessionAuthority)
                )
                return await authority.authenticate(
                    principal,
                    session_token,
                    csrf_required=credentials.csrf_required,
                    csrf_token=credentials.csrf_token,
                    lock_for_mutation=credentials.lock_session,
                )

            authenticated = await execute_in_action(
                self._container,
                validate,
                {AuthenticatedPrincipal: principal},
            )
            return Result.ok(authenticated)
        except DatabaseUnavailable as error:
            unavailable = IdentityServiceUnavailable()
            unavailable.__cause__ = error
            return Result.fail(unavailable)
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def recover_csrf(self) -> Result[str]:
        try:
            browser_credentials = self._session_credentials()
            recovery_credentials = SessionCredentials(
                session_token=browser_credentials.session_token,
                csrf_required=False,
                lock_session=True,
            )
            result = await self._execute(RecoverCsrfCommand(), credentials=recovery_credentials)
            return result.on_match(
                lambda value: Result.ok(value.token),
                lambda failure: Result.fail(failure.error, details=failure.details),
            )
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    @overload
    async def execute(self, command: LoginCommand) -> Result[LoginResult]: ...

    @overload
    async def execute[ResultT](self, command: Command[ResultT]) -> Result[ResultT]: ...

    async def execute(self, command: Command[Any]) -> Result[Any]:
        return await self._execute(command)

    async def execute_internal[ResultT](self, command: Command[ResultT]) -> Result[ResultT]:
        """Trusted administrative entry point, omitted from the public Identity contract."""
        return await self._execute(command, trusted_internal=True)

    async def query[ResultT](self, query: Query[ResultT]) -> Result[ResultT]:
        return await self._execute(query)

    async def _execute[ResultT](
        self,
        operation: Command[ResultT] | Query[ResultT],
        *,
        credentials: SessionCredentials | None = None,
        trusted_internal: bool = False,
    ) -> Result[ResultT]:
        try:
            metadata = getattr(operation, "authorization", None)
            mode = getattr(metadata, "mode", None)
            context: Mapping[type[object], object] | None
            if trusted_internal:
                if mode != "internal" or not isinstance(operation, Command):
                    raise AuthorizationDenied()
                context = None
            elif mode == "public":
                context = None
            elif mode == "protected":
                session = credentials or self._session_credentials()
                if session.session_token is None:
                    raise SessionAuthenticationRejected()
                principal = await self._resolve_principal(session.session_token)
                context = {AuthenticatedPrincipal: principal}
            else:
                raise AuthorizationDenied()

            async def execute_action(action: AsyncContainer) -> ResultT:
                if trusted_internal:
                    authorizer = await action.get(AuthorizationDecisionPort)
                    await require_internal_authorized(authorizer, operation, AuthorizationDenied())
                elif mode == "protected":
                    authority = cast(
                        IdentitySessionAuthority, await action.get(IdentitySessionAuthority)
                    )
                    await authority.authenticate(
                        principal,
                        session.session_token or "",
                        csrf_required=session.csrf_required,
                        csrf_token=session.csrf_token,
                        lock_for_mutation=session.lock_session,
                    )
                    facts = await authority.authorization_facts(principal, operation)
                    authorizer = await action.get(AuthorizationDecisionPort)
                    await require_authorized(authorizer, operation, facts, AuthorizationDenied())
                return await Mediator(self._registry, action.get).execute(operation)

            value = await execute_in_action(self._container, execute_action, context)

            if isinstance(operation, LoginCommand) and isinstance(value, LoginRejectedOutcome):
                return Result.fail(SessionAuthenticationRejected())
            return Result.ok(value)
        except DatabaseUnavailable as error:
            unavailable = IdentityServiceUnavailable()
            unavailable.__cause__ = error
            return Result.fail(unavailable)
        except IdentityAuthenticationRejected as error:
            rejected = SessionAuthenticationRejected()
            rejected.__cause__ = error
            return Result.fail(rejected)
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def _resolve_principal(self, token: str | None) -> AuthenticatedPrincipal:
        verifier = cast(SessionTokenVerifier, await self._container.get(SessionTokenVerifier))

        async def legacy_session_lookup(user_id: UUID, legacy_token: str) -> UUID | None:
            async def lookup(action: AsyncContainer) -> UUID | None:
                sessions = await action.get(SessionRepository)
                hasher = await action.get(TokenHasher)
                return cast(
                    UUID | None,
                    await sessions.session_id_for_token(hasher.digest(legacy_token), user_id),
                )

            return await execute_in_action(self._container, lookup)

        return await resolve_signed_principal(token, verifier, legacy_session_lookup)

    def _session_credentials(self) -> SessionCredentials:
        if not isinstance(self._credentials.identity, SessionCredentials):
            raise SessionAuthenticationRejected()
        return self._credentials.identity
