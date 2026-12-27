"""Identity's authenticated, authorized command and query boundary."""

from typing import Any, TypeVar, cast
from uuid import UUID

from dishka import AsyncContainer

from identity.application.authentication.login import LoginCommand, LoginRejectedOutcome
from identity.application.authentication.session_validation import (
    authenticate_session,
    resolve_signed_principal,
)
from identity.application.interfaces.security import TokenHasher
from identity.application.interfaces.session_tokens import SessionTokenVerifier
from identity.application.interfaces.sessions import SessionRepository
from identity.application.sessions.recover_csrf import RecoverCsrfCommand
from identity.contracts import (
    AuthenticatedPrincipal,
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
from shared.authorization.credentials import RequestCredentials, SessionCredentials
from shared.authorization.dispatch import require_authorized
from shared.authorization.interfaces import (
    AuthorizationDecisionPort,
    AuthorizationDenied,
    AuthorizationUnavailable,
)
from shared.authorization.models import AuthorizationRequest
from shared.db.errors import DatabaseFailure, DatabaseUnavailable
from shared.infra.dispatch import dispatch_registered, execute_in_action
from shared.mediator import Command, HandlerRegistry, Query, UnsupportedCommandOrQuery
from shared.result import Result

ResultT = TypeVar("ResultT")
_SYSTEM_SUBJECT = UUID(int=0)
_EXPECTED_ERRORS = (
    AuthenticationRejected,
    SessionAuthenticationRejected,
    IdentityValidationError,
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
                sessions = await action.get(SessionRepository)
                hasher = await action.get(TokenHasher)
                return await authenticate_session(
                    sessions,
                    hasher,
                    session_token,
                    principal.user_id,
                    principal.session_id,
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
            result = await self._dispatch(RecoverCsrfCommand(), credentials=recovery_credentials)
            return result.on_match(
                lambda value: Result.ok(value.token),
                lambda failure: Result.fail(failure.error, details=failure.details),
            )
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def execute(self, command: Command[ResultT]) -> Result[ResultT]:
        return await self._dispatch(command)

    async def execute_internal(self, command: Command[ResultT]) -> Result[ResultT]:
        """Trusted administrative entry point, omitted from the public Identity contract."""
        return await self._dispatch(command, trusted_internal=True)

    async def query(self, query: Query[ResultT]) -> Result[ResultT]:
        return await self._dispatch(query)

    async def _dispatch(
        self,
        operation: Command[ResultT] | Query[ResultT],
        *,
        credentials: SessionCredentials | None = None,
        trusted_internal: bool = False,
    ) -> Result[ResultT]:
        try:
            metadata = getattr(operation, "authorization", None)
            mode = getattr(metadata, "mode", None)
            if trusted_internal:
                if mode != "internal" or not isinstance(operation, Command):
                    raise AuthorizationDenied()
                return await dispatch_registered(
                    self._container,
                    self._registry,
                    operation,
                    self._authorize_internal,
                )
            if mode == "internal":
                raise AuthorizationDenied()
            if mode == "public":
                result: Result[ResultT] = await dispatch_registered(
                    self._container, self._registry, operation
                )
                if isinstance(operation, LoginCommand) and isinstance(
                    result.value, LoginRejectedOutcome
                ):
                    return Result.fail(SessionAuthenticationRejected())
                return result
            if mode != "protected":
                raise AuthorizationDenied()

            session = credentials or self._session_credentials()
            if session.session_token is None:
                raise SessionAuthenticationRejected()
            principal = await self._resolve_principal(session.session_token)

            async def authorize_action(
                action: AsyncContainer, message: Command[Any] | Query[Any]
            ) -> Command[Any] | Query[Any]:
                sessions = await action.get(SessionRepository)
                hasher = await action.get(TokenHasher)
                await authenticate_session(
                    sessions,
                    hasher,
                    session.session_token or "",
                    principal.user_id,
                    principal.session_id,
                    csrf_required=session.csrf_required,
                    csrf_token=session.csrf_token,
                    lock_for_mutation=session.lock_session,
                )
                authority = await action.get(IdentitySessionAuthority)
                facts = await authority.authorization_facts(principal, message)
                authorizer = await action.get(AuthorizationDecisionPort)
                await require_authorized(
                    authorizer,
                    message,
                    facts,
                    AuthorizationDenied(),
                )
                return message

            return await dispatch_registered(
                self._container,
                self._registry,
                operation,
                authorize_action,
                context={AuthenticatedPrincipal: principal},
            )
        except DatabaseUnavailable as error:
            unavailable = IdentityServiceUnavailable()
            unavailable.__cause__ = error
            return Result.fail(unavailable)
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

    @staticmethod
    async def _authorize_internal(
        action: AsyncContainer, operation: Command[Any] | Query[Any]
    ) -> Command[Any] | Query[Any]:
        authorizer = await action.get(AuthorizationDecisionPort)
        await require_authorized(
            authorizer,
            operation,
            AuthorizationRequest(_SYSTEM_SUBJECT, "", "system", subject_type="system"),
            AuthorizationDenied(),
        )
        return operation

    def _session_credentials(self) -> SessionCredentials:
        if not isinstance(self._credentials.identity, SessionCredentials):
            raise SessionAuthenticationRejected()
        return self._credentials.identity
