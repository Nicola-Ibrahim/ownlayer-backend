"""Hub's authenticated, authorized command and query boundary."""

from collections.abc import AsyncGenerator
from typing import Any, TypeVar
from uuid import UUID

from dishka import AsyncContainer
from pydantic import JsonValue

from hub.application.environments.process_pull_request_closed import (
    ProcessPullRequestClosedCommand,
)
from hub.application.resources.get_resource_operation import OperationProgressReader
from hub.application.shared.errors import HubApplicationError, ledger_unavailable
from hub.authorization import authorize_operation
from hub.contracts import GitHubWebhookProcessor
from hub.contracts import HubFacade as HubFacadeContract
from hub.domain.errors import DomainError
from hub.infra.persistence.authorization_facts import AuthorizationFactsReader
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityAuthenticationRejected,
    IdentityServiceUnavailable,
    IdentitySessionAuthority,
)
from identity.contracts import IdentityFacade as IdentityFacadeContract
from shared.authorization.credentials import RequestCredentials, SessionCredentials
from shared.authorization.dispatch import require_authorized
from shared.authorization.interfaces import (
    AuthenticationRequired,
    AuthorizationDecisionPort,
    AuthorizationDenied,
    AuthorizationUnavailable,
)
from shared.authorization.models import AuthorizationRequest
from shared.db.errors import DatabaseFailure, DatabaseUnavailable
from shared.infra.dispatch import dispatch_registered
from shared.mediator import Command, HandlerRegistry, Query, UnsupportedCommandOrQuery
from shared.result import Result

ResultT = TypeVar("ResultT")
_SYSTEM_SUBJECT = UUID(int=0)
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
        return await self._dispatch(command)

    async def query(self, query: Query[ResultT]) -> Result[ResultT]:
        return await self._dispatch(query)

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
        result = await self._dispatch(command, trusted_internal=True)
        return result.on_match(
            lambda _: Result.ok(None),
            lambda failure: Result.fail(failure.error, details=failure.details),
        )

    async def _dispatch(
        self,
        operation: Command[ResultT] | Query[ResultT],
        *,
        trusted_internal: bool = False,
    ) -> Result[ResultT]:
        try:
            mode = getattr(getattr(operation, "authorization", None), "mode", None)
            if trusted_internal:
                if mode != "internal" or not isinstance(operation, Command):
                    raise AuthorizationDenied()
                return await dispatch_registered(
                    self._container,
                    self._registry,
                    operation,
                    self._authorize_internal,
                )
            if mode != "protected":
                raise AuthorizationDenied()

            credentials = self._session_credentials()
            principal = await self._authenticate(credentials)

            async def authorize_action(
                action: AsyncContainer, message: Command[Any] | Query[Any]
            ) -> Command[Any] | Query[Any]:
                facts_reader = await action.get(AuthorizationFactsReader)
                authorizer = await action.get(AuthorizationDecisionPort)
                facts = await facts_reader.read(subject_id=principal.user_id, operation=message)
                authorized = await authorize_operation(message, facts, authorizer)
                if credentials.csrf_required:
                    authority = await action.get(IdentitySessionAuthority)
                    try:
                        await authority.validate(
                            principal,
                            credentials.session_token or "",
                            csrf_token=credentials.csrf_token,
                            csrf_required=True,
                            lock_for_mutation=credentials.lock_session,
                        )
                    except IdentityAuthenticationRejected as error:
                        raise AuthenticationRequired() from error
                return authorized

            async def revalidate_before_deferred_execution() -> None:
                if credentials.csrf_required:
                    await self._authenticate(
                        SessionCredentials(
                            session_token=credentials.session_token,
                            lock_session=credentials.lock_session,
                        )
                    )

            return await dispatch_registered(
                self._container,
                self._registry,
                operation,
                authorize_action,
                revalidate_before_deferred_execution,
                {AuthenticatedPrincipal: principal},
            )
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
            csrf_token=credentials.csrf_token,
            csrf_required=credentials.csrf_required,
            lock_session=credentials.lock_session,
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
        if isinstance(error, (IdentityAuthenticationRejected, AuthenticationRequired)):
            raise AuthenticationRequired() from error
        raise AuthenticationRequired() from error

    @staticmethod
    async def _authorize_internal(
        action: AsyncContainer, operation: Command[Any] | Query[Any]
    ) -> Command[Any] | Query[Any]:
        authorizer = await action.get(AuthorizationDecisionPort)
        await require_authorized(
            authorizer,
            operation,
            AuthorizationRequest(_SYSTEM_SUBJECT, "", "system", subject_type="system"),
            AuthorizationDenied(message="The token does not permit this action"),
        )
        return operation

    def _session_credentials(self) -> SessionCredentials:
        if not isinstance(self._credentials.identity, SessionCredentials):
            raise AuthenticationRequired()
        return self._credentials.identity
