"""Hub request boundary: Identity authentication, OPA, ACTION transaction, Mediator."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any, TypeVar, cast
from uuid import UUID

from dishka import AsyncContainer, Scope
from pydantic import JsonValue

from hub.application.environments.process_pull_request_closed import (
    ProcessPullRequestClosedCommand,
)
from hub.application.projects.get_project_summary import GetProjectSummaryQuery
from hub.application.resources.get_resource_operation import (
    GetResourceOperationQuery,
    OperationProgressReader,
)
from hub.application.services.list_services import ListServicesQuery
from hub.application.shared.errors import HubApplicationError, ledger_unavailable
from hub.application.shared.external_execution import (
    ExternalCall,
    ExternalFailurePersistence,
    ExternalProviderOperation,
    ExternalResultPersistence,
)
from hub.application.source_control.repositories.queries import ListRepositoriesQuery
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
from shared.db.unit_of_work import SQLAlchemyUnitOfWork
from shared.mediator import Command, HandlerRegistry, Mediator, Query, UnsupportedCommandOrQuery
from shared.mediator.registry import ExternalOperationRegistration
from shared.result import Result

ResultT = TypeVar("ResultT")
ActionResultT = TypeVar("ActionResultT")
_SYSTEM_SUBJECT = UUID(int=0)
_EXPECTED_ERRORS = (
    HubApplicationError,
    DomainError,
    AuthenticationRequired,
    AuthorizationDenied,
    AuthorizationUnavailable,
    IdentityServiceUnavailable,
    DatabaseFailure,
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
        progress_reader = await self._container.get(OperationProgressReader)
        async with progress_reader.subscribe(project_id, operation_id) as subscription:
            while True:
                await subscription.wait(2.0)
                result = await self.query(
                    GetResourceOperationQuery(project_id=project_id, operation_id=operation_id)
                )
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
        result = await self._execute_internal(command)
        if result.is_fail:
            return Result.fail(result.failure.error, details=result.failure.details)
        return Result.ok(None)

    async def _execute_internal(self, command: Command[ResultT]) -> Result[ResultT]:
        """Execute a trusted command only from a typed, non-user integration method."""
        try:
            self._assert_registered(command)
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
                        AuthorizationRequest(
                            _SYSTEM_SUBJECT,
                            "",
                            "system",
                            subject_type="system",
                        ),
                        AuthorizationDenied(message="The token does not permit this action"),
                    )
                    return await mediator.execute(command)

                return Result.ok(await self._run_uow(unit, run))
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def _execute(self, operation: Command[ResultT] | Query[ResultT]) -> Result[ResultT]:
        try:
            self._assert_registered(operation)
            if operation.authorization.mode != "protected":
                raise AuthorizationDenied()
            credentials = self._credentials.identity
            if not isinstance(credentials, SessionCredentials):
                raise AuthenticationRequired()
            if credentials.session_token is None:
                raise AuthenticationRequired()
            session_token = credentials.session_token
            identity_result = await self._identity.authenticate(
                session_token,
                csrf_token=credentials.csrf_token,
                csrf_required=credentials.csrf_required,
                lock_session=credentials.lock_session,
            )
            if identity_result.is_fail:
                identity_error = identity_result.failure.error
                if isinstance(identity_error, IdentityAuthenticationRejected):
                    raise AuthenticationRequired() from identity_error
                if isinstance(identity_error, IdentityServiceUnavailable):
                    raise identity_error
                raise AuthenticationRequired() from identity_error
            principal = identity_result.value
            external_registration = self._registry.external_operations.get(type(operation))
            handler_type = (
                external_registration.handler_type
                if external_registration is not None
                else self._registry.commands.get(type(operation))
                if isinstance(operation, Command)
                else self._registry.queries.get(type(operation))
            )
            if handler_type is None:
                raise UnsupportedCommandOrQuery("Unsupported command or query")
            if external_registration is not None:
                return await self._execute_provider_operation(
                    operation,
                    external_registration,
                    principal,
                    credentials,
                    session_token,
                )
            async with self._container(
                context={AuthenticatedPrincipal: principal}, scope=Scope.ACTION
            ) as action:
                facts_reader = await action.get(AuthorizationFactsReader)
                authorizer = await action.get(AuthorizationDecisionPort)
                unit = await action.get(SQLAlchemyUnitOfWork)
                mediator = Mediator(self._registry, action.get)

                async def run() -> ResultT:
                    authorized_operation = await self._authorized_operation(
                        facts_reader, authorizer, operation, principal.user_id
                    )
                    if credentials.csrf_required:
                        session_authority = await action.get(IdentitySessionAuthority)
                        try:
                            await session_authority.validate(
                                principal,
                                session_token,
                                csrf_token=credentials.csrf_token,
                                csrf_required=True,
                                lock_for_mutation=credentials.lock_session,
                            )
                        except IdentityAuthenticationRejected as error:
                            raise AuthenticationRequired() from error
                    result = await mediator.dispatch(authorized_operation)
                    return result

                try:
                    return Result.ok(await unit.run(run))
                except DatabaseUnavailable as error:
                    raise ledger_unavailable() from error
        except _EXPECTED_ERRORS as error:
            return Result.fail(error)

    async def _execute_provider_operation(
        self,
        operation: Command[ResultT] | Query[ResultT],
        registration: ExternalOperationRegistration,
        principal: AuthenticatedPrincipal,
        credentials: SessionCredentials,
        session_token: str,
    ) -> Result[ResultT]:
        actor_id = principal.user_id
        handler_type = registration.handler_type
        external_call: ExternalCall[Any]
        async with self._container(
            context={AuthenticatedPrincipal: principal}, scope=Scope.ACTION
        ) as action:
            facts_reader = await action.get(AuthorizationFactsReader)
            authorizer = await action.get(AuthorizationDecisionPort)
            unit = await action.get(SQLAlchemyUnitOfWork)
            handler = cast(ExternalProviderOperation[Any, Any], await action.get(handler_type))

            async def prepare() -> tuple[Command[ResultT] | Query[ResultT], ExternalCall[Any]]:
                authorized = await self._authorized_operation(
                    facts_reader, authorizer, operation, actor_id
                )
                if credentials.csrf_required:
                    await self._validate_identity_in_action(
                        action, principal, session_token, credentials
                    )
                return authorized, await handler.prepare_external(authorized)

            try:
                authorized_operation, external_call = await unit.run(prepare)
            except DatabaseUnavailable as error:
                raise ledger_unavailable() from error

        if credentials.csrf_required:
            self._require_authentication(
                await self._identity.authenticate(
                    session_token,
                    csrf_required=False,
                    lock_session=credentials.lock_session,
                )
            )
        try:
            provider_result = await external_call.execute()
        except Exception as error:
            if registration.persists_result:
                await self._persist_external_failure(
                    operation,
                    registration,
                    principal,
                    credentials,
                    session_token,
                    error,
                )
            raise
        if not registration.persists_result:
            return Result.ok(cast(ResultT, provider_result))

        async with self._container(
            context={AuthenticatedPrincipal: principal}, scope=Scope.ACTION
        ) as action:
            facts_reader = await action.get(AuthorizationFactsReader)
            authorizer = await action.get(AuthorizationDecisionPort)
            unit = await action.get(SQLAlchemyUnitOfWork)
            persistence_handler = cast(
                ExternalResultPersistence[Any, Any, ResultT], await action.get(handler_type)
            )

            async def persist() -> ResultT:
                authorized = await self._authorized_operation(
                    facts_reader, authorizer, operation, actor_id
                )
                if credentials.csrf_required:
                    await self._validate_identity_in_action(
                        action, principal, session_token, credentials
                    )
                return await persistence_handler.persist_external(authorized, provider_result)

            try:
                return Result.ok(await unit.run(persist))
            except DatabaseUnavailable as error:
                raise ledger_unavailable() from error

    async def _persist_external_failure(
        self,
        operation: Command[ResultT] | Query[ResultT],
        registration: ExternalOperationRegistration,
        principal: AuthenticatedPrincipal,
        credentials: SessionCredentials,
        session_token: str,
        provider_error: Exception,
    ) -> None:
        if not callable(getattr(registration.handler_type, "fail_external", None)):
            return
        async with self._container(
            context={AuthenticatedPrincipal: principal}, scope=Scope.ACTION
        ) as action:
            persistence_handler = cast(Any, await action.get(registration.handler_type))
            fail_external = getattr(persistence_handler, "fail_external", None)
            if not callable(fail_external):
                return
            facts_reader = await action.get(AuthorizationFactsReader)
            authorizer = await action.get(AuthorizationDecisionPort)
            unit = await action.get(SQLAlchemyUnitOfWork)
            failure_persistence = cast(ExternalFailurePersistence[Any], persistence_handler)

            async def persist_failure() -> None:
                authorized = await self._authorized_operation(
                    facts_reader, authorizer, operation, principal.user_id
                )
                if credentials.csrf_required:
                    await self._validate_identity_in_action(
                        action, principal, session_token, credentials
                    )
                await failure_persistence.fail_external(authorized, provider_error)

            try:
                await unit.run(persist_failure)
            except DatabaseUnavailable as error:
                raise ledger_unavailable() from error

    async def _validate_identity_in_action(
        self,
        action: AsyncContainer,
        principal: AuthenticatedPrincipal,
        session_token: str,
        credentials: SessionCredentials,
    ) -> None:
        authority = await action.get(IdentitySessionAuthority)
        try:
            await authority.validate(
                principal,
                session_token,
                csrf_token=credentials.csrf_token,
                csrf_required=credentials.csrf_required,
                lock_for_mutation=credentials.lock_session,
            )
        except IdentityAuthenticationRejected as error:
            raise AuthenticationRequired() from error

    @staticmethod
    def _require_authentication(result: Result[AuthenticatedPrincipal]) -> None:
        if result.is_fail:
            error = result.failure.error
            if isinstance(error, IdentityServiceUnavailable):
                raise error
            raise AuthenticationRequired() from error

    async def _authorized_operation(
        self,
        facts_reader: AuthorizationFactsReader,
        authorizer: AuthorizationDecisionPort,
        operation: Command[ResultT] | Query[ResultT],
        actor_id: UUID,
    ) -> Command[ResultT] | Query[ResultT]:
        facts = await facts_reader.read(subject_id=actor_id, operation=operation)
        decision = await require_authorized(
            authorizer,
            operation,
            facts,
            lambda reason: self._denied(reason),
        )
        if isinstance(operation, ListRepositoriesQuery):
            if decision.visibility is None:
                raise AuthorizationDenied()
            return cast(
                Command[ResultT] | Query[ResultT],
                ListRepositoriesQuery(
                    project_id=operation.project_id,
                    visibility=decision.visibility,
                ),
            )
        if isinstance(operation, ListServicesQuery):
            if decision.visibility is None:
                raise AuthorizationDenied()
            return cast(
                Command[ResultT] | Query[ResultT],
                ListServicesQuery(
                    project_id=operation.project_id,
                    visibility=decision.visibility,
                ),
            )
        if isinstance(operation, GetProjectSummaryQuery):
            if decision.visibility is None:
                raise AuthorizationDenied()
            return cast(
                Command[ResultT] | Query[ResultT],
                GetProjectSummaryQuery(
                    project_id=operation.project_id,
                    visibility=decision.visibility,
                ),
            )
        return operation

    @staticmethod
    def _denied(reason: str | None) -> Exception:
        if reason == "not_found":
            return HubApplicationError(
                "not_found", "Resource or project not found", kind="not_found"
            )
        return AuthorizationDenied(message="The token does not permit this action")

    def _assert_registered(self, operation: object) -> None:
        if isinstance(operation, Command):
            registered = type(operation) in self._registry.commands
        elif isinstance(operation, Query):
            registered = type(operation) in self._registry.queries
        else:
            raise UnsupportedCommandOrQuery("Unsupported command or query")
        if not registered:
            raise UnsupportedCommandOrQuery("Unsupported command or query")

    @staticmethod
    async def _run_uow(
        unit: SQLAlchemyUnitOfWork, action: Callable[[], Awaitable[ActionResultT]]
    ) -> ActionResultT:
        try:
            return await unit.run(action)
        except DatabaseUnavailable as error:
            raise ledger_unavailable() from error
