"""Hub's authenticated, authorized command and query boundary."""

import asyncio
from collections.abc import Mapping
from typing import cast

from dishka import AsyncContainer, Scope

from backend_core.authorization.contracts import (
    AuthenticationRequired,
    AuthorizationDecisionPort,
    AuthorizationDenied,
    AuthorizationUnavailable,
    RequestCredentials,
    SessionCredentials,
)
from backend_core.authorization.enforcement import require_internal_authorized
from backend_core.db.unit_of_work import execute_in_action
from backend_core.mediator import (
    Command,
    HandlerRegistry,
    Mediator,
    Query,
    UnsupportedCommandOrQuery,
)
from backend_core.result import Result
from hub.application.interfaces.authorization import AuthorizationRepository
from hub.application.shared.errors import HubApplicationError, ledger_unavailable
from hub.authorization import authorize_operation
from hub.domain.errors import DomainError
from identity.application.authentication.current_session import GetCurrentSessionQuery
from identity.application.authentication.session_validation import (
    AuthenticatedPrincipal,
    authenticate_session,
)
from identity.application.interfaces.security import TokenHasher
from identity.application.interfaces.sessions import SessionRepository
from identity.application.shared.errors import IdentityServiceUnavailable
from identity.domain.errors import SessionAuthenticationRejected
from identity.infra.facade import IdentityFacade
from shared.db.errors import DatabaseFailure, DatabaseUnavailable

_HUB_OPERATION_TIMEOUT_SECONDS = 60
_EXPECTED_ERRORS = (
    HubApplicationError,
    DomainError,
    AuthenticationRequired,
    AuthorizationDenied,
    AuthorizationUnavailable,
    IdentityServiceUnavailable,
    DatabaseFailure,
    UnsupportedCommandOrQuery,
)


class HubFacade:
    def __init__(
        self,
        container: AsyncContainer,
        credentials: RequestCredentials | None,
        registry: HandlerRegistry,
        *,
        in_action: bool = False,
    ) -> None:
        self._container = container
        self._credentials = credentials
        self._registry = registry
        self._in_action = in_action

    async def execute[ResultT](self, operation: Command[ResultT]) -> Result[ResultT]:
        trusted_internal = operation.authorization.mode == "internal" and (
            self._credentials is None or self._credentials.trusted_source is not None
        )
        return await self._execute(operation, trusted_internal=trusted_internal)

    async def query[ResultT](self, query: Query[ResultT]) -> Result[ResultT]:
        return await self._execute(query)

    async def _execute[ResultT](
        self,
        operation: Command[ResultT] | Query[ResultT],
        *,
        trusted_internal: bool = False,
    ) -> Result[ResultT]:
        try:
            async with asyncio.timeout(_HUB_OPERATION_TIMEOUT_SECONDS):
                registration = self._registry.registration_for(operation)
                mode = operation.authorization.mode
                context: Mapping[type[object], object] | None = None
                if self._in_action:
                    trusted_internal = mode == "internal"
                    if registration.external_io:
                        raise AuthorizationDenied()
                    if mode == "protected":
                        principal = cast(
                            AuthenticatedPrincipal,
                            await self._container.get(AuthenticatedPrincipal),
                        )
                    elif mode == "internal" and trusted_internal and isinstance(operation, Command):
                        principal = None
                    else:
                        raise AuthorizationDenied()
                else:
                    if trusted_internal:
                        if mode != "internal" or not isinstance(operation, Command):
                            raise AuthorizationDenied()
                        principal = None
                        context = None
                    else:
                        if mode != "protected":
                            raise AuthorizationDenied()
                        principal = await self._resolve_principal(self._session_credentials())
                        context = {AuthenticatedPrincipal: principal}

                async def authorize(action: AsyncContainer) -> Command[ResultT] | Query[ResultT]:
                    return await self._authorize(
                        action,
                        operation,
                        principal=principal,
                        trusted_internal=trusted_internal,
                    )

                async def dispatch(action: AsyncContainer) -> ResultT:
                    authorized = await authorize(action)
                    return await Mediator(self._registry, action.get).execute(authorized)

                if self._in_action:
                    value = await dispatch(self._container)
                elif registration.external_io:
                    authorized = await execute_in_action(self._container, authorize, context)
                    async with self._container(
                        scope=Scope.ACTION,
                        context=None if context is None else dict(context),
                    ) as action:
                        value = await Mediator(self._registry, action.get).execute(authorized)
                else:
                    value = await execute_in_action(self._container, dispatch, context)
                return Result.ok(value)
        except TimeoutError as error:
            timeout_error = HubApplicationError(
                "operation_timed_out",
                "The operation exceeded its total execution time limit",
                kind="unavailable",
            )
            timeout_error.__cause__ = error
            return Result.fail(timeout_error)
        except DatabaseUnavailable as error:
            unavailable = ledger_unavailable()
            unavailable.__cause__ = error
            return Result.fail(unavailable)
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def _authorize[ResultT](
        self,
        action: AsyncContainer,
        operation: Command[ResultT] | Query[ResultT],
        *,
        principal: AuthenticatedPrincipal | None,
        trusted_internal: bool,
    ) -> Command[ResultT] | Query[ResultT]:
        if trusted_internal:
            authorizer = await action.get(AuthorizationDecisionPort)
            await require_internal_authorized(
                authorizer,
                operation,
                AuthorizationDenied(message="The token does not permit this action"),
            )
        elif principal is None:
            raise AuthorizationDenied()
        else:
            credentials = self._session_credentials()
            if credentials.session_token is None:
                raise AuthenticationRequired()
            sessions = cast(SessionRepository, await action.get(SessionRepository))
            hasher = cast(TokenHasher, await action.get(TokenHasher))
            try:
                await authenticate_session(
                    sessions,
                    hasher,
                    credentials.session_token,
                    principal.user_id,
                    principal.session_id,
                    csrf_required=credentials.csrf_required,
                    csrf_token=credentials.csrf_token,
                    lock_for_mutation=credentials.lock_session,
                )
            except SessionAuthenticationRejected as error:
                raise AuthenticationRequired() from error

            repository = await action.get(AuthorizationRepository)
            authorizer = await action.get(AuthorizationDecisionPort)
            facts = await repository.read(subject_id=principal.user_id, operation=operation)
            return await authorize_operation(operation, facts, authorizer)
        return operation

    async def _resolve_principal(self, credentials: SessionCredentials) -> AuthenticatedPrincipal:
        if credentials.session_token is None:
            raise AuthenticationRequired()
        if self._credentials is not None and self._credentials.principal_user_id is not None:
            if self._credentials.principal_session_id is not None:
                return AuthenticatedPrincipal(
                    self._credentials.principal_user_id,
                    self._credentials.principal_session_id,
                )
        identity = cast(IdentityFacade, await self._container.get(IdentityFacade))
        result = await identity.query(GetCurrentSessionQuery())
        if result.is_fail:
            failure = result.failure.error
            if isinstance(failure, (IdentityServiceUnavailable, DatabaseFailure)):
                raise failure
            raise AuthenticationRequired() from failure
        principal = AuthenticatedPrincipal(result.value.user_id, result.value.session_id)
        if self._credentials is not None:
            self._credentials.principal_user_id = principal.user_id
            self._credentials.principal_session_id = principal.session_id
        return principal

    def _session_credentials(self) -> SessionCredentials:
        if self._credentials is None or not isinstance(
            self._credentials.identity, SessionCredentials
        ):
            raise AuthenticationRequired()
        return self._credentials.identity
