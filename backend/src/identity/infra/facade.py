"""Identity's authenticated, authorized command and query boundary."""

from typing import cast
from uuid import UUID

from dishka import AsyncContainer

from backend_core.authorization.contracts import (
    AuthorizationDecisionPort,
    AuthorizationDenied,
    AuthorizationRequest,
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
)
from identity.application.authentication.session_validation import (
    AuthenticatedPrincipal,
    authenticate_session,
    resolve_signed_principal,
)
from identity.application.interfaces.security import TokenHasher
from identity.application.interfaces.session_tokens import SessionTokenVerifier
from identity.application.interfaces.sessions import SessionRepository
from identity.application.shared.errors import IdentityServiceUnavailable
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
    IdentityServiceUnavailable,
    DatabaseFailure,
    AuthorizationDenied,
    AuthorizationUnavailable,
    UnsupportedCommandOrQuery,
)


class IdentityFacade:
    def __init__(
        self,
        container: AsyncContainer,
        credentials: RequestCredentials,
        registry: HandlerRegistry,
        *,
        in_action: bool = False,
    ) -> None:
        self._container = container
        self._credentials = credentials
        self._registry = registry
        self._in_action = in_action

    async def execute[ResultT](self, command: Command[ResultT]) -> Result[ResultT]:
        return await self._execute(command)

    async def query[ResultT](self, query: Query[ResultT]) -> Result[ResultT]:
        return await self._execute(query)

    async def _execute[ResultT](
        self,
        operation: Command[ResultT] | Query[ResultT],
    ) -> Result[ResultT]:
        try:
            mode = operation.authorization.mode
            context: dict[type[object], object] | None = None
            session: SessionCredentials | None = None
            principal: AuthenticatedPrincipal | None = None
            if mode == "protected":
                session = self._session_credentials()
                if session.session_token is None:
                    raise SessionAuthenticationRejected()
                principal = self._request_principal() or await self._resolve_principal(
                    session.session_token
                )
                context = {AuthenticatedPrincipal: principal}
            elif mode != "public" and not (self._in_action and mode == "internal"):
                raise AuthorizationDenied()

            async def dispatch(action: AsyncContainer) -> ResultT:
                if mode == "internal":
                    authorizer = cast(
                        AuthorizationDecisionPort, await action.get(AuthorizationDecisionPort)
                    )
                    await require_internal_authorized(authorizer, operation, AuthorizationDenied())
                elif mode == "protected":
                    assert principal is not None and session is not None
                    sessions = cast(SessionRepository, await action.get(SessionRepository))
                    hasher = cast(TokenHasher, await action.get(TokenHasher))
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
                    resource_kind = operation.authorization.resource or "identity"
                    resource_id = principal.session_id
                    owner_id: UUID | None = principal.user_id
                    target_exists: bool | None = True
                    if resource_kind == "session":
                        requested_session_id = getattr(operation, "session_id", None)
                        if isinstance(requested_session_id, UUID):
                            resource_id = requested_session_id
                        owner_id, target_exists = await sessions.session_authority(resource_id)
                    facts = AuthorizationRequest(
                        subject_id=principal.user_id,
                        action=operation.authorization.action or "",
                        resource_kind=resource_kind,
                        resource_id=resource_id,
                        owner_id=owner_id,
                        target_exists=target_exists,
                    )
                    authorizer = cast(
                        AuthorizationDecisionPort, await action.get(AuthorizationDecisionPort)
                    )
                    await require_authorized(authorizer, operation, facts, AuthorizationDenied())
                return await Mediator(self._registry, action.get).execute(operation)

            value = (
                await dispatch(self._container)
                if self._in_action
                else await execute_in_action(self._container, dispatch, context)
            )
            if isinstance(operation, LoginCommand) and isinstance(value, LoginRejectedOutcome):
                return Result.fail(SessionAuthenticationRejected())
            return Result.ok(value)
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

    def _session_credentials(self) -> SessionCredentials:
        if not isinstance(self._credentials.identity, SessionCredentials):
            raise SessionAuthenticationRejected()
        return self._credentials.identity

    def _request_principal(self) -> AuthenticatedPrincipal | None:
        user_id = self._credentials.principal_user_id
        session_id = self._credentials.principal_session_id
        if user_id is None or session_id is None:
            return None
        return AuthenticatedPrincipal(user_id, session_id)
