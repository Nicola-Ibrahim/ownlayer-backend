"""Hub's authenticated, authorized command and query boundary."""

import asyncio
from collections.abc import Mapping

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
from hub.contracts import HubFacade as HubFacadeContract
from hub.domain.errors import DomainError
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityAuthenticationRejected,
    IdentityServiceUnavailable,
    IdentitySessionAuthority,
)
from identity.contracts import (
    IdentityFacade as IdentityFacadeContract,
)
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


class HubFacade(HubFacadeContract):
    def __init__(
        self,
        container: AsyncContainer,
        identity: IdentityFacadeContract | None,
        credentials: RequestCredentials | None,
        registry: HandlerRegistry,
    ) -> None:
        self._container = container
        self._identity = identity
        self._credentials = credentials
        self._registry = registry

    async def execute[ResultT](self, command: Command[ResultT]) -> Result[ResultT]:
        return await self._execute(command)

    async def execute_internal[ResultT](self, command: Command[ResultT]) -> Result[ResultT]:
        """Execute a typed command for an already authenticated trusted service boundary."""
        return await self._execute(command, trusted_internal=True)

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
                return await self._execute_operation(
                    operation,
                    trusted_internal=trusted_internal,
                )
        except TimeoutError as error:
            timeout_error = HubApplicationError(
                "operation_timed_out",
                "The operation exceeded its total execution time limit",
                kind="unavailable",
            )
            timeout_error.__cause__ = error
            return Result.fail(timeout_error)

    async def _execute_operation[ResultT](
        self,
        operation: Command[ResultT] | Query[ResultT],
        *,
        trusted_internal: bool,
    ) -> Result[ResultT]:
        try:
            registration = self._registry.registration_for(operation)
            mode = operation.authorization.mode
            context: Mapping[type[object], object] | None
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

            if registration.external_io:
                authorized = await execute_in_action(
                    self._container,
                    lambda action: self._authorize(
                        action, operation, principal=principal, trusted_internal=trusted_internal
                    ),
                    context,
                )
                async with self._container(
                    scope=Scope.ACTION,
                    context=None if context is None else dict(context),
                ) as action:
                    value = await self._mediate(action, authorized)
            else:

                async def execute_action(action: AsyncContainer) -> ResultT:
                    authorized = await self._authorize(
                        action, operation, principal=principal, trusted_internal=trusted_internal
                    )
                    return await self._mediate(action, authorized)

                value = await execute_in_action(self._container, execute_action, context)
            return Result.ok(value)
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
            authority = await action.get(IdentitySessionAuthority)
            try:
                await authority.authenticate(
                    principal,
                    credentials.session_token or "",
                    csrf_required=credentials.csrf_required,
                    csrf_token=credentials.csrf_token,
                    lock_for_mutation=credentials.lock_session,
                )
            except IdentityAuthenticationRejected as error:
                raise AuthenticationRequired() from error

            repository = await action.get(AuthorizationRepository)
            authorizer = await action.get(AuthorizationDecisionPort)
            facts = await repository.read(subject_id=principal.user_id, operation=operation)
            return await authorize_operation(operation, facts, authorizer)
        return operation

    async def _mediate[ResultT](
        self,
        action: AsyncContainer,
        operation: Command[ResultT] | Query[ResultT],
    ) -> ResultT:
        return await Mediator(self._registry, action.get).execute(operation)

    async def _resolve_principal(self, credentials: SessionCredentials) -> AuthenticatedPrincipal:
        if credentials.session_token is None:
            raise AuthenticationRequired()
        if self._identity is None:
            raise AuthenticationRequired()
        result = await self._identity.resolve_principal(credentials.session_token)
        if result.is_ok:
            return result.value
        error = result.failure.error
        if isinstance(error, IdentityServiceUnavailable):
            raise error
        if isinstance(error, DatabaseUnavailable):
            raise IdentityServiceUnavailable() from error
        if isinstance(error, DatabaseFailure):
            raise error
        raise AuthenticationRequired() from error

    def _session_credentials(self) -> SessionCredentials:
        if self._credentials is None or not isinstance(
            self._credentials.identity, SessionCredentials
        ):
            raise AuthenticationRequired()
        return self._credentials.identity
