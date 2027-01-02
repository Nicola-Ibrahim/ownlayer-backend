"""Hub authenticates with Identity, authorizes with OPA, then dispatches in ACTION."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from dishka import Scope

from backend_core.authorization.contracts import (
    AuthenticationRequired,
    AuthorizationDecision,
    AuthorizationDecisionPort,
    AuthorizationRequest,
    AuthorizationUnavailable,
    RequestCredentials,
    SessionCredentials,
)
from backend_core.mediator import HandlerRegistration, HandlerRegistry
from backend_core.result import Result
from backend_core.unit_of_work import UnitOfWork
from handler_registries import HUB_HANDLERS
from hub.application.delivery.workflows.list_workflows import ListWorkflowsQuery
from hub.application.interfaces.authorization import AuthorizationRepository
from hub.application.projects.get_project import GetProjectHandler, GetProjectQuery
from hub.application.projects.get_project_summary import (
    GetProjectSummaryHandler,
    GetProjectSummaryQuery,
)
from hub.application.resources.delete_resource import DeleteResourceCommand, DeleteResourceHandler
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.connect_repository import ConnectRepositoryCommand
from hub.application.source_control.repositories.list_repositories import ListRepositoriesQuery
from hub.application.source_control.source.review_source_import import (
    ReviewSourceImportHandler,
    ReviewSourceImportQuery,
)
from hub.infra.facade import HubFacade
from identity.application.authentication.current_session import (
    CurrentSessionResult,
    GetCurrentSessionQuery,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.security import TokenHasher
from identity.application.interfaces.sessions import SessionAuthenticationState, SessionRepository
from identity.domain.errors import SessionAuthenticationRejected
from identity.domain.session.session import Session
from identity.domain.user.user import User
from identity.domain.user.username import Username
from identity.infra.facade import IdentityFacade
from shared.db.errors import DatabaseFailure, DatabaseUnavailable


class _Container:
    def __init__(self, reader, authorizer, handler, handler_type=GetProjectHandler):
        self.reader, self.authorizer, self.handler = reader, authorizer, handler
        self.handler_type = handler_type
        self.entered = False
        self.action_open = False
        self.commits = 0
        self.in_transaction = False
        self.context = {}
        self.commit_failure = None
        self.session_validations = 0
        self.session_error = None
        self.legacy_identity = None

    def __call__(self, *, scope, context=None):
        assert scope is Scope.ACTION
        self.context = context or {}
        return self

    async def __aenter__(self):
        self.entered = True
        self.action_open = True
        return self

    async def __aexit__(self, *_args):
        self.action_open = False
        return False

    async def get(self, dependency):
        if dependency is AuthorizationRepository:
            return self.reader
        if dependency is AuthorizationDecisionPort:
            return self.authorizer
        if dependency is IdentityFacade and self.legacy_identity is not None:
            return self.legacy_identity
        if dependency is SessionRepository:
            container = self

            class Sessions:
                async def load_authentication_state(
                    self, *, token_digest, session_id, lock_for_mutation=False
                ):
                    assert container.action_open and container.in_transaction
                    container.session_validations += 1
                    if container.session_error is not None:
                        raise container.session_error
                    principal = container.context[AuthenticatedPrincipal]
                    user = User.register(principal.user_id, Username("caller"), datetime.now(UTC))
                    session = Session.start(principal.session_id, user, datetime.now(UTC))
                    return SessionAuthenticationState(
                        session=session,
                        user=user,
                        csrf_digest="csrf-digest",
                    )

                async def session_id_for_token(self, _digest, _user_id):
                    raise AssertionError("the test uses a verified session claim")

            return Sessions()
        if dependency is TokenHasher:

            class Hasher:
                def digest(self, token):
                    return token

                def matches(self, _token, _digest):
                    return True

            return Hasher()
        if dependency is UnitOfWork:
            container = self

            class Unit:
                async def run(self, action):
                    container.in_transaction = True
                    try:
                        result = await action()
                        if container.commit_failure is not None:
                            raise container.commit_failure
                        container.commits += 1
                        return result
                    finally:
                        container.in_transaction = False

            return Unit()
        if dependency is self.handler_type:
            return self.handler
        raise AssertionError(f"unexpected dependency: {dependency}")


class _Reader:
    def __init__(self, actor_id, project_id):
        self.actor_id, self.project_id = actor_id, project_id
        self.operations = []
        self.container = None

    async def read(self, *, subject_id, operation):
        assert self.container.in_transaction
        self.operations.append(operation)
        assert subject_id == self.actor_id
        requested_project_id = getattr(operation, "project_id", self.project_id)
        return AuthorizationRequest(
            subject_id=subject_id,
            action="",
            resource_kind="projects",
            project_id=requested_project_id,
            requested_project_id=requested_project_id,
            role="admin" if requested_project_id == self.project_id else None,
        )


class _Authorizer:
    def __init__(self, allowed, visibility=None):
        self.allowed = allowed
        self.visibility = visibility
        self.requests = []
        self.container = None

    async def evaluate(self, request):
        assert self.container.in_transaction
        self.requests.append(request)
        return AuthorizationDecision(self.allowed, "unit-test", visibility=self.visibility)


def _facade(identity_result, *, allowed=True, visibility=None, handler_type=GetProjectHandler):
    user_id = identity_result.value.user_id if identity_result.is_ok else uuid4()
    project_id = uuid4()
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(allowed, visibility)
    calls = []

    class Handler:
        async def execute(self, query):
            calls.append(query)
            return "project-view"

    container = _Container(reader, authorizer, Handler(), handler_type)
    reader.container = authorizer.container = container
    principal = (
        identity_result.value if identity_result.is_ok else AuthenticatedPrincipal(user_id, uuid4())
    )
    credentials = RequestCredentials(
        identity=SessionCredentials("browser-jwt"),
        principal_user_id=principal.user_id,
        principal_session_id=principal.session_id,
    )
    facade = HubFacade(container, credentials, HUB_HANDLERS)
    return facade, None, reader, authorizer, calls, container, user_id, project_id


def _credentials(
    principal: AuthenticatedPrincipal,
    *,
    csrf_token: str | None = None,
    csrf_required: bool = False,
) -> RequestCredentials:
    return RequestCredentials(
        identity=SessionCredentials(
            "browser-jwt",
            csrf_token=csrf_token,
            csrf_required=csrf_required,
            lock_session=csrf_required,
        ),
        principal_user_id=principal.user_id,
        principal_session_id=principal.session_id,
    )


def test_project_summary_uses_only_the_opa_service_visibility_scope():
    facade, _, _, _, calls, _, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4())),
        visibility="all",
        handler_type=GetProjectSummaryHandler,
    )

    result = asyncio.run(facade.query(GetProjectSummaryQuery(project_id=project_id)))

    assert result.is_ok
    assert calls[0].visibility == "all"


def test_project_summary_fails_closed_when_opa_omits_service_visibility():
    facade, _, _, _, calls, container, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4())),
        handler_type=GetProjectSummaryHandler,
    )

    result = asyncio.run(facade.query(GetProjectSummaryQuery(project_id=project_id)))

    assert result.is_fail
    assert calls == []
    assert container.commits == 0


def test_hub_stops_when_session_validation_rejects_browser_session():
    facade, _, _, _, calls, container, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4()))
    )
    container.session_error = SessionAuthenticationRejected()
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_fail
    assert isinstance(result.failure.error, AuthenticationRequired)
    assert calls == []
    assert container.entered
    assert container.session_validations == 1


def test_session_database_outage_is_not_misreported_as_invalid_credentials():
    facade, _, _, _, calls, container, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4()))
    )
    container.session_error = DatabaseUnavailable()
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_fail
    assert isinstance(result.failure.error, HubApplicationError)
    assert result.failure.error.code == "platform_unavailable"
    assert calls == []
    assert container.entered


def test_session_database_failure_is_not_misreported_as_invalid_credentials():
    facade, _, _, _, calls, container, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4()))
    )
    container.session_error = DatabaseFailure()
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_fail
    assert isinstance(result.failure.error, DatabaseFailure)
    assert calls == []
    assert container.entered


def test_commit_failure_never_becomes_a_successful_hub_result():
    facade, _, _, _, _, container, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4()))
    )
    failure = DatabaseFailure()
    container.commit_failure = failure

    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))

    assert result.is_fail
    assert result.failure.error is failure


def test_opa_denial_prevents_handler_and_transaction_commit():
    facade, _, _, _, calls, container, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4())), allowed=False
    )
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_fail
    assert calls == []
    assert container.commits == 0


def test_opa_denial_prevents_resource_deletion_handler() -> None:
    facade, _, _, authorizer, calls, container, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4())),
        allowed=False,
        handler_type=DeleteResourceHandler,
    )

    result = asyncio.run(
        facade.execute(DeleteResourceCommand(project_id=project_id, resource_id=uuid4()))
    )

    assert result.is_fail
    assert calls == []
    assert container.commits == 0
    assert authorizer.requests[0].action == "resources.delete"


def test_cross_project_query_is_denied_before_opa_and_handler() -> None:
    facade, _, reader, authorizer, calls, container, _, _ = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4()))
    )

    requested_project_id = uuid4()

    async def deny_missing_membership(request):
        authorizer.requests.append(request)
        return AuthorizationDecision(request.role is not None, "unit-test")

    authorizer.evaluate = deny_missing_membership
    result = asyncio.run(facade.query(GetProjectQuery(project_id=requested_project_id)))

    assert result.is_fail
    assert calls == []
    assert authorizer.requests[0].requested_project_id == requested_project_id
    assert authorizer.requests[0].role is None
    assert container.commits == 0
    assert reader.operations


def test_opa_unavailable_prevents_handler_and_transaction_commit():
    facade, _, _, authorizer, calls, container, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4()))
    )

    async def unavailable(request):
        authorizer.requests.append(request)
        raise AuthorizationUnavailable("OPA is unavailable")

    authorizer.evaluate = unavailable
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_fail
    assert isinstance(result.failure.error, AuthorizationUnavailable)
    assert calls == []
    assert container.commits == 0


def test_opa_denial_prevents_source_archive_inspection():
    user_id, project_id = uuid4(), uuid4()
    principal = AuthenticatedPrincipal(user_id, uuid4())
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(False)
    calls = []

    class Handler:
        async def execute(self, query):
            calls.append(query)
            raise AssertionError("archive inspection must not happen after OPA denial")

    container = _Container(reader, authorizer, Handler(), ReviewSourceImportHandler)
    reader.container = authorizer.container = container
    facade = HubFacade(
        container,
        _credentials(principal),
        HUB_HANDLERS,
    )

    result = asyncio.run(
        facade.query(
            ReviewSourceImportQuery(
                project_id=project_id,
                connector_id=uuid4(),
                archive=b"source bytes",
            )
        )
    )

    assert result.is_fail
    assert calls == []
    assert container.commits == 0
    assert authorizer.requests[0].action == "source_control.source_import.review"


def test_authorized_query_dispatches_with_trusted_actor_inside_action():
    user_id = uuid4()
    project_id = uuid4()
    principal = AuthenticatedPrincipal(user_id, uuid4())
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(True)
    calls = []

    class Handler:
        async def execute(self, query):
            calls.append(query)
            return "project-view"

    container = _Container(reader, authorizer, Handler())
    reader.container = authorizer.container = container
    facade = HubFacade(container, _credentials(principal), HUB_HANDLERS)
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_ok and result.value == "project-view"
    assert container.context[AuthenticatedPrincipal].user_id == user_id
    assert not hasattr(calls[0], "actor_id")
    assert authorizer.requests[0].action == "projects.get"
    assert authorizer.requests[0].role == "admin"
    assert container.commits == 1


def test_legacy_signed_session_claim_uses_identity_query_only_for_session_lookup():
    user_id, session_id, project_id = uuid4(), uuid4(), uuid4()
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(True)
    calls = []

    class LegacyIdentityFacade:
        async def query(self, query):
            assert isinstance(query, GetCurrentSessionQuery)
            calls.append(query)
            return Result.ok(CurrentSessionResult(user_id=user_id, session_id=session_id))

    class Handler:
        async def execute(self, query):
            return "legacy-session-view"

    container = _Container(reader, authorizer, Handler())
    container.legacy_identity = LegacyIdentityFacade()
    reader.container = authorizer.container = container
    credentials = RequestCredentials(
        identity=SessionCredentials("legacy-signed-token"),
        principal_user_id=user_id,
    )
    facade = HubFacade(container, credentials, HUB_HANDLERS)

    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))

    assert result.is_ok and result.value == "legacy-session-view"
    assert len(calls) == 1
    assert container.session_validations == 1
    assert credentials.principal_session_id == session_id


def test_repository_visibility_is_propagated_only_from_opa_decision():
    user_id, project_id = uuid4(), uuid4()
    cursor = uuid4()
    principal = AuthenticatedPrincipal(user_id, uuid4())
    reader = _Reader(user_id, project_id)

    class VisibilityAuthorizer(_Authorizer):
        async def evaluate(self, request):
            await super().evaluate(request)
            return AuthorizationDecision(True, "unit-test", visibility="assigned")

    authorizer = VisibilityAuthorizer(True)
    calls = []

    class Handler:
        async def execute(self, query):
            calls.append(query)
            return ()

    registry = HandlerRegistry([HandlerRegistration(ListRepositoriesQuery, Handler)])
    container = _Container(reader, authorizer, Handler(), Handler)
    reader.container = authorizer.container = container
    facade = HubFacade(
        container,
        _credentials(principal),
        registry,
    )

    result = asyncio.run(
        facade.query(
            ListRepositoriesQuery(project_id=project_id, visibility="all", after=cursor, limit=17)
        )
    )

    assert result.is_ok
    assert len(calls) == 1
    assert calls[0].visibility == "assigned"
    assert calls[0].after == cursor
    assert calls[0].limit == 17


def test_external_io_handler_executes_after_authorization_transaction_closes():
    user_id, project_id = uuid4(), uuid4()
    principal = AuthenticatedPrincipal(user_id, uuid4())
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(True)
    container = None

    class Handler:
        async def execute(self, query):
            assert container.action_open
            assert not container.in_transaction
            return query.project_id

    registry = HandlerRegistry([HandlerRegistration(ListWorkflowsQuery, Handler, external_io=True)])
    container = _Container(reader, authorizer, Handler(), Handler)
    reader.container = authorizer.container = container
    facade = HubFacade(
        container,
        _credentials(principal),
        registry,
    )

    result = asyncio.run(
        facade.query(ListWorkflowsQuery(project_id=project_id, repository_id=uuid4()))
    )

    assert result.is_ok and result.value == project_id
    assert container.commits == 1


def test_hub_facade_enforces_total_operation_deadline(monkeypatch):
    import hub.infra.facade as facade_module

    monkeypatch.setattr(facade_module, "_HUB_OPERATION_TIMEOUT_SECONDS", 0.001)
    facade, _, _, _, _, container, _, project_id = _facade(
        Result.ok(AuthenticatedPrincipal(uuid4(), uuid4()))
    )

    class SlowHandler:
        async def execute(self, query):
            await asyncio.sleep(0.02)
            return "too-late"

    container.handler = SlowHandler()

    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))

    assert result.is_fail
    assert result.failure.error.code == "operation_timed_out"
    assert container.commits == 0


def test_execute_only_provider_handler_runs_after_authorization_and_csrf_validation():
    user_id, project_id = uuid4(), uuid4()
    principal = AuthenticatedPrincipal(user_id, uuid4())
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(True)
    container = None

    class Handler:
        async def execute(self, command):
            assert container.action_open and not container.in_transaction
            assert container.context[AuthenticatedPrincipal].user_id == user_id
            return "repository-view"

    registry = HandlerRegistry(
        [HandlerRegistration(ConnectRepositoryCommand, Handler, external_io=True)],
    )
    container = _Container(reader, authorizer, Handler(), Handler)
    reader.container = authorizer.container = container
    facade = HubFacade(
        container,
        _credentials(principal, csrf_token="csrf", csrf_required=True),
        registry,
    )

    result = asyncio.run(
        facade.execute(
            ConnectRepositoryCommand(
                project_id=project_id,
                connector_id=uuid4(),
                provider_repository_id="123",
            )
        )
    )

    assert result.is_ok and result.value == "repository-view"
    assert container.commits == 1
    assert container.session_validations == 1
