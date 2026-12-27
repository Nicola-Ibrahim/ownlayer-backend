"""Hub's authenticated, authorized command and query boundary."""

from collections.abc import AsyncGenerator, Mapping
from typing import Any, TypeVar
from uuid import UUID

from dishka import AsyncContainer, Scope
from pydantic import JsonValue

from hub.application.environments.process_pull_request_closed import (
    ProcessPullRequestClosedCommand,
)
from hub.application.resources.get_resource_operation import OperationProgressReader
from hub.application.shared.errors import HubApplicationError, ledger_unavailable
from hub.contracts import GitHubWebhookProcessor
from hub.contracts import HubFacade as HubFacadeContract
from hub.domain.errors import DomainError
from hub.infra.authorization import authorize_protected_operation
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityServiceUnavailable,
)
from identity.contracts import IdentityFacade as IdentityFacadeContract
from shared.authorization.credentials import RequestCredentials, SessionCredentials
from shared.authorization.enforcement import require_internal_authorized
from shared.authorization.interfaces import (
    AuthenticationRequired,
    AuthorizationDecisionPort,
    AuthorizationDenied,
    AuthorizationUnavailable,
)
from shared.db.errors import DatabaseFailure, DatabaseUnavailable
from shared.infra.action import execute_in_action
from shared.mediator import Command, HandlerRegistry, Mediator, Query, UnsupportedCommandOrQuery
from shared.result import Result

ResultT = TypeVar("ResultT")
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


class HubFacade(HubFacadeContract, GitHubWebhookProcessor):
    def __init__(
        self,
        container: AsyncContainer,
        identity: IdentityFacadeContract,
        credentials: RequestCredentials,
        registry: HandlerRegistry,
    ) -> None:
        self._container = container
        self._identity = identity
        self._credentials = credentials
        self._registry = registry

    async def execute(self, command: Command[ResultT]) -> Result[ResultT]:
        return await self._execute(command)

    async def query(self, query: Query[ResultT]) -> Result[ResultT]:
        return await self._execute(query)

    async def stream_operation_progress(
        self, project_id: UUID, operation_id: UUID
    ) -> AsyncGenerator[Result[dict[str, JsonValue]], None]:
        reader = await self._container.get(OperationProgressReader)
        async for result in reader.updates(project_id, operation_id):
            if result.is_fail:
                yield Result.fail(result.failure.error, details=result.failure.details)
                return
            yield Result.ok(result.value.model_dump(mode="json"))

    async def process_closed_pull_request(
        self,
        *,
        provider_repository_id: str,
        pull_request_number: int,
        delivery_id: UUID,
    ) -> Result[None]:
        command = ProcessPullRequestClosedCommand(
            provider_repository_id=provider_repository_id,
            pull_request_number=pull_request_number,
            delivery_id=delivery_id,
        )
        result = await self._execute(command, trusted_internal=True)
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def _execute(
        self,
        operation: Command[ResultT] | Query[ResultT],
        *,
        trusted_internal: bool = False,
    ) -> Result[ResultT]:
        try:
            mode = getattr(getattr(operation, "authorization", None), "mode", None)
            principal: AuthenticatedPrincipal | None = None
            credentials: SessionCredentials | None = None
            context: Mapping[type[object], object] | None = None
            if trusted_internal:
                if mode != "internal" or not isinstance(operation, Command):
                    raise AuthorizationDenied()
            else:
                if mode != "protected":
                    raise AuthorizationDenied()
                credentials = self._session_credentials()
                principal = await self._authenticate(credentials)

                context = {AuthenticatedPrincipal: principal}

            async def authorize_message(
                action: AsyncContainer,
                message: Command[ResultT] | Query[ResultT],
            ) -> Command[ResultT] | Query[ResultT]:
                if trusted_internal:
                    authorizer = await action.get(AuthorizationDecisionPort)
                    await require_internal_authorized(
                        authorizer,
                        message,
                        AuthorizationDenied(message="The token does not permit this action"),
                    )
                    return message
                if principal is None or credentials is None:
                    raise AuthorizationDenied()
                return await authorize_protected_operation(
                    action,
                    message,
                    principal=principal,
                    credentials=self._credentials,
                )

            registration = self._registry.handlers.get(type(operation))
            if registration is not None and registration.external_io:
                authorized = await execute_in_action(
                    self._container,
                    lambda action: authorize_message(action, operation),
                    context,
                )
                async with self._container(
                    scope=Scope.ACTION,
                    context=None if context is None else dict(context),
                ) as action:
                    value = await Mediator(self._registry, action.get).execute(authorized)
            else:

                async def execute_action(action: AsyncContainer) -> ResultT:
                    authorized = await authorize_message(action, operation)
                    return await Mediator(self._registry, action.get).execute(authorized)

                value = await execute_in_action(self._container, execute_action, context)
            return Result.ok(value)
        except DatabaseUnavailable as error:
            unavailable = ledger_unavailable()
            unavailable.__cause__ = error
            return Result.fail(unavailable)
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def _authenticate(self, credentials: SessionCredentials) -> AuthenticatedPrincipal:
        if credentials.session_token is None:
            raise AuthenticationRequired()
        result = await self._identity.authenticate(
            credentials.session_token,
            csrf_required=False,
            lock_session=False,
        )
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

    async def _reauthorize_persistence(
        self,
        action: AsyncContainer,
        operation: Command[Any] | Query[Any],
        principal: AuthenticatedPrincipal,
    ) -> Command[Any] | Query[Any]:
        """Revalidate a provider-spanning write at the Facade authorization boundary."""
        return await authorize_protected_operation(
            action,
            operation,
            principal=principal,
            credentials=self._credentials,
        )

    def _session_credentials(self) -> SessionCredentials:
        if not isinstance(self._credentials.identity, SessionCredentials):
            raise AuthenticationRequired()
        return self._credentials.identity
