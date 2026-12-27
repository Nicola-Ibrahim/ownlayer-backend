"""Hub authenticates with Identity, authorizes with OPA, then dispatches in ACTION."""

import asyncio
from uuid import uuid4

from dishka import Scope
from handler_registries import HUB_HANDLERS

from hub.application.delivery.workflows.queries import ListWorkflowsQuery
from hub.application.projects.get_project import GetProjectHandler, GetProjectQuery
from hub.application.projects.get_project_summary import (
    GetProjectSummaryHandler,
    GetProjectSummaryQuery,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.shared.external_execution import ExternalCall
from hub.application.source_control.repositories.connect import ConnectRepositoryCommand
from hub.application.source_control.repositories.queries import ListRepositoriesQuery
from hub.application.source_control.source.review_import import (
    ReviewSourceImportHandler,
    ReviewSourceImportQuery,
)
from hub.infra.facade import HubFacade
from hub.infra.persistence.authorization_facts import AuthorizationFactsReader
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityServiceUnavailable,
    IdentitySessionAuthority,
)
from shared.application.interfaces.unit_of_work import UnitOfWork
from shared.authorization.credentials import RequestCredentials, SessionCredentials
from shared.authorization.interfaces import (
    AuthenticationRequired,
    AuthorizationDecisionPort,
    AuthorizationUnavailable,
)
from shared.authorization.models import AuthorizationDecision, AuthorizationRequest
from shared.db.errors import DatabaseFailure, DatabaseUnavailable
from shared.mediator import HandlerRegistry
from shared.result import Result


class _Identity:
    def __init__(self, result):
        self.result = result
        self.credentials = []

    async def authenticate(self, session_token, **kwargs):
        self.credentials.append((session_token, kwargs))
        return self.result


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
        if dependency is AuthorizationFactsReader:
            return self.reader
        if dependency is AuthorizationDecisionPort:
            return self.authorizer
        if dependency is IdentitySessionAuthority:
            container = self

            class SessionAuthority:
                async def validate(self, *_args, **_kwargs):
                    assert container.action_open and container.in_transaction

            return SessionAuthority()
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
        return AuthorizationRequest(
            subject_id=subject_id,
            action="",
            resource_kind="projects",
            project_id=self.project_id,
            requested_project_id=self.project_id,
            role="admin",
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
    identity = _Identity(identity_result)
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(allowed, visibility)
    calls = []

    class Handler:
        async def execute(self, query):
            calls.append(query)
            return "project-view"

    container = _Container(reader, authorizer, Handler(), handler_type)
    reader.container = authorizer.container = container
    credentials = RequestCredentials(SessionCredentials("browser-jwt"))
    facade = HubFacade(container, identity, credentials, HUB_HANDLERS)
    return facade, identity, reader, authorizer, calls, container, user_id, project_id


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


def test_hub_stops_when_identity_rejects_browser_session():
    facade, identity, _, _, calls, container, _, project_id = _facade(
        Result.fail(AuthenticationRequired())
    )
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_fail
    assert isinstance(result.failure.error, AuthenticationRequired)
    assert identity.credentials[0][0] == "browser-jwt"
    assert calls == []
    assert not container.entered


def test_identity_store_outage_is_preserved_as_service_unavailable():
    facade, _, _, _, calls, container, _, project_id = _facade(
        Result.fail(IdentityServiceUnavailable())
    )
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_fail
    assert isinstance(result.failure.error, IdentityServiceUnavailable)
    assert calls == []
    assert not container.entered


def test_identity_database_outage_is_not_misreported_as_invalid_credentials():
    facade, _, _, _, calls, container, _, project_id = _facade(Result.fail(DatabaseUnavailable()))
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_fail
    assert isinstance(result.failure.error, IdentityServiceUnavailable)
    assert calls == []
    assert not container.entered


def test_unexpected_identity_database_failure_is_not_misreported_as_invalid_credentials():
    facade, _, _, _, calls, container, _, project_id = _facade(Result.fail(DatabaseFailure()))
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_fail
    assert isinstance(result.failure.error, DatabaseFailure)
    assert calls == []
    assert not container.entered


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
    identity = _Identity(Result.ok(AuthenticatedPrincipal(user_id, uuid4())))
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(False)
    calls = []

    class Handler:
        async def prepare_external(self, query):
            calls.append(query)
            return ExternalCall(lambda: _not_executed())

    async def _not_executed():
        raise AssertionError("archive inspection must not happen after OPA denial")

    container = _Container(reader, authorizer, Handler(), ReviewSourceImportHandler)
    reader.container = authorizer.container = container
    facade = HubFacade(
        container,
        identity,
        RequestCredentials(SessionCredentials("browser-jwt")),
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
    identity = _Identity(Result.ok(AuthenticatedPrincipal(user_id, uuid4())))
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(True)
    calls = []

    class Handler:
        async def execute(self, query):
            calls.append(query)
            return "project-view"

    container = _Container(reader, authorizer, Handler())
    reader.container = authorizer.container = container
    credentials = RequestCredentials(SessionCredentials("browser-jwt"))
    facade = HubFacade(container, identity, credentials, HUB_HANDLERS)
    result = asyncio.run(facade.query(GetProjectQuery(project_id=project_id)))
    assert result.is_ok and result.value == "project-view"
    assert container.context[AuthenticatedPrincipal].user_id == user_id
    assert not hasattr(calls[0], "actor_id")
    assert authorizer.requests[0].action == "projects.get"
    assert authorizer.requests[0].role == "admin"
    assert container.commits == 1


def test_repository_visibility_is_propagated_only_from_opa_decision():
    user_id, project_id = uuid4(), uuid4()
    cursor = uuid4()
    identity = _Identity(Result.ok(AuthenticatedPrincipal(user_id, uuid4())))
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

    registry = HandlerRegistry(queries=((ListRepositoriesQuery, Handler),), commands=())
    container = _Container(reader, authorizer, Handler(), Handler)
    reader.container = authorizer.container = container
    facade = HubFacade(
        container,
        identity,
        RequestCredentials(SessionCredentials("browser-jwt")),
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


def test_external_provider_execution_happens_after_action_session_closes():
    user_id, project_id = uuid4(), uuid4()
    identity = _Identity(Result.ok(AuthenticatedPrincipal(user_id, uuid4())))
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(True)
    container = None

    class Handler:
        async def prepare_external(self, query):
            assert container.action_open
            assert container.in_transaction

            async def invoke():
                assert not container.action_open
                assert not container.in_transaction
                return "provider-result"

            return ExternalCall(invoke)

    registry = HandlerRegistry(
        queries=((ListWorkflowsQuery, Handler),),
        commands=(),
        external_operations=((ListWorkflowsQuery, Handler, False),),
    )
    container = _Container(reader, authorizer, Handler(), Handler)
    reader.container = authorizer.container = container
    facade = HubFacade(
        container,
        identity,
        RequestCredentials(SessionCredentials("browser-jwt")),
        registry,
    )

    result = asyncio.run(
        facade.query(ListWorkflowsQuery(project_id=project_id, repository_id=uuid4()))
    )

    assert result.is_ok and result.value == "provider-result"
    assert container.commits == 1


def test_provider_result_is_persisted_in_a_new_authorized_action():
    user_id, project_id = uuid4(), uuid4()
    identity = _Identity(Result.ok(AuthenticatedPrincipal(user_id, uuid4())))
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(True)
    container = None

    class Handler:
        async def prepare_external(self, command):
            assert container.action_open and container.in_transaction

            async def invoke():
                assert not container.action_open and not container.in_transaction
                return "validated-provider-repository"

            return ExternalCall(invoke)

        async def persist_external(self, command, provider_result):
            assert container.action_open and container.in_transaction
            assert container.context[AuthenticatedPrincipal].user_id == user_id
            assert provider_result == "validated-provider-repository"
            return "repository-view"

    registry = HandlerRegistry(
        commands=((ConnectRepositoryCommand, Handler),),
        queries=(),
        external_operations=((ConnectRepositoryCommand, Handler, True),),
    )
    container = _Container(reader, authorizer, Handler(), Handler)
    reader.container = authorizer.container = container
    facade = HubFacade(
        container,
        identity,
        RequestCredentials(
            SessionCredentials("browser-jwt", csrf_token="csrf", csrf_required=True)
        ),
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
    assert container.commits == 2
    assert len(identity.credentials) == 2


def test_external_failure_is_persisted_in_a_new_authorized_action():
    user_id, project_id = uuid4(), uuid4()
    identity = _Identity(Result.ok(AuthenticatedPrincipal(user_id, uuid4())))
    reader = _Reader(user_id, project_id)
    authorizer = _Authorizer(True)
    container = None
    provider_error = HubApplicationError(
        "providerrequest_invalid", "GitHub rejected the request", kind="invalid"
    )
    recorded = []

    class Handler:
        async def prepare_external(self, command):
            assert container.action_open and container.in_transaction

            async def invoke():
                assert not container.action_open and not container.in_transaction
                raise provider_error

            return ExternalCall(invoke)

        async def fail_external(self, command, error):
            assert container.action_open and container.in_transaction
            assert container.context[AuthenticatedPrincipal].user_id == user_id
            recorded.append((command, error))

    registry = HandlerRegistry(
        commands=((ConnectRepositoryCommand, Handler),),
        queries=(),
        external_operations=((ConnectRepositoryCommand, Handler, True),),
    )
    container = _Container(reader, authorizer, Handler(), Handler)
    reader.container = authorizer.container = container
    facade = HubFacade(
        container,
        identity,
        RequestCredentials(
            SessionCredentials("browser-jwt", csrf_token="csrf", csrf_required=True)
        ),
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

    assert result.is_fail and result.failure.error is provider_error
    assert len(recorded) == 1 and recorded[0][1] is provider_error
    assert container.commits == 2
    assert len(identity.credentials) == 2
