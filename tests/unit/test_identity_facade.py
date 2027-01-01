"""Identity CQRS discovery and trusted dispatch declarations."""

import asyncio
import importlib
from typing import get_args, get_type_hints
from uuid import uuid4

import pytest
from dishka import Scope
from pydantic import BaseModel

from api.composition import make_api_container
from api.settings.config import APISettings
from backend_core.authorization.contracts import (
    AuthorizationDenied,
    RequestCredentials,
    SessionCredentials,
)
from backend_core.authorization.enforcement import authorization_action_for
from backend_core.mediator import HandlerDiscovery, Query
from backend_settings import BackendSettings
from handler_registries import IDENTITY_HANDLERS
from hub.application.interfaces.source_control import (
    GitHubDeploymentReader,
    GitHubRepositoryReader,
    GitHubWorkflowReader,
)
from hub.infra.github.deployments import GitHubDeployments
from hub.infra.github.pull_requests import GitHubPullRequests
from hub.infra.github.workflows import GitHubWorkflows
from identity.application import __name__ as identity_application_package
from identity.application.authentication.login import LoginCommand, LoginRejectedOutcome
from identity.application.profile.get_profile import GetProfileHandler, GetProfileQuery
from identity.application.sessions.list_sessions import ListSessionsQuery
from identity.application.sessions.recover_csrf import RecoverCsrfResult
from identity.application.sessions.revoke_session import RevokeSessionCommand
from identity.application.users.create_user import CreateUserCommand
from identity.contracts import AuthenticatedPrincipal, IdentityServiceUnavailable
from identity.infra.facade import IdentityFacade
from shared.db.errors import DatabaseUnavailable
from shared.db.settings import DatabaseSettings


def test_identity_discovery_contains_only_business_cqrs_types() -> None:
    registry = HandlerDiscovery.discover(importlib.import_module(identity_application_package))
    assert registry.handlers == IDENTITY_HANDLERS.handlers
    cqrs_types = tuple(registry.handlers)
    assert all(
        command_or_query.authorization.mode in {"public", "protected", "internal"}
        for command_or_query in cqrs_types
    )
    assert all(
        command_or_query.authorization.mode == "public"
        or authorization_action_for(command_or_query)
        for command_or_query in cqrs_types
    )
    assert {message for message in registry.handlers if issubclass(message, Query)} == {
        GetProfileQuery,
        ListSessionsQuery,
    }
    assert not any(
        "AuthenticateSession" in command_or_query.__name__ for command_or_query in cqrs_types
    )


def test_every_identity_handler_returns_only_pydantic_models() -> None:
    for registration in IDENTITY_HANDLERS.handlers.values():
        return_type = get_type_hints(registration.handler_type.execute)["return"]
        return_types = get_args(return_type) or (return_type,)
        assert all(
            isinstance(value_type, type) and issubclass(value_type, BaseModel)
            for value_type in return_types
        ), registration.handler_type.__qualname__


def test_business_action_ids_and_public_classification_are_explicit() -> None:
    assert authorization_action_for(RevokeSessionCommand) == "identity.sessions.revoke"
    assert authorization_action_for("identity.csrf.recover") == "identity.csrf.recover"
    assert LoginCommand.authorization.mode == "public"
    assert GetProfileQuery.authorization.action == "identity.profile.get"
    with pytest.raises(ValueError, match="No stable authorization action"):
        authorization_action_for(object())


def test_internal_command_cannot_enter_ordinary_identity_execution() -> None:
    class Container:
        async def get(self, _key):
            raise AssertionError("internal command must be rejected before dependency resolution")

    facade = IdentityFacade(Container(), RequestCredentials(), IDENTITY_HANDLERS)
    result = asyncio.run(
        facade.execute(CreateUserCommand(username="alice", password="safe-password"))
    )
    assert result.is_fail
    assert isinstance(result.failure.error, AuthorizationDenied)
    assert not hasattr(facade, "execute_internal")


def test_identity_authentication_maps_database_outage_to_public_service_error(monkeypatch) -> None:
    import identity.infra.facade as facade_module

    facade = IdentityFacade(object(), RequestCredentials(), IDENTITY_HANDLERS)
    failure = DatabaseUnavailable(details={"sqlstate": "08006"})

    async def unavailable(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(facade, "_resolve_principal", unavailable)
    monkeypatch.setattr(facade_module, "execute_in_action", unavailable)
    result = asyncio.run(facade.authenticate("signed-session-token"))

    assert result.is_fail
    assert isinstance(result.failure.error, IdentityServiceUnavailable)
    assert result.failure.error.__cause__ is failure


def test_resolve_principal_verifies_signed_identity_without_session_validation() -> None:
    user_id, session_id = uuid4(), uuid4()

    class TokenVerifier:
        def principal(self, token):
            assert token == "signed-session-token"
            return user_id, session_id

    class Container:
        async def get(self, dependency):
            from identity.application.interfaces.session_tokens import SessionTokenVerifier

            assert dependency is SessionTokenVerifier
            return TokenVerifier()

        def __call__(self, **_kwargs):
            raise AssertionError("signed tokens with a session id need no lookup transaction")

    facade = IdentityFacade(Container(), RequestCredentials(), IDENTITY_HANDLERS)
    result = asyncio.run(facade.resolve_principal("signed-session-token"))

    assert result.is_ok
    assert result.value == AuthenticatedPrincipal(user_id, session_id)


def test_identity_authentication_keeps_invalid_session_as_authentication_failure(
    monkeypatch,
) -> None:
    from identity.domain.errors import SessionAuthenticationRejected

    facade = IdentityFacade(object(), RequestCredentials(), IDENTITY_HANDLERS)

    async def rejected(_token):
        raise SessionAuthenticationRejected()

    monkeypatch.setattr(facade, "_resolve_principal", rejected)
    result = asyncio.run(facade.authenticate("invalid-session-token"))

    assert result.is_fail
    assert isinstance(result.failure.error, SessionAuthenticationRejected)


def test_committed_rejected_login_outcome_maps_to_authentication_failure() -> None:
    from backend_core.unit_of_work import UnitOfWork
    from identity.application.authentication.login import LoginHandler
    from identity.domain.errors import SessionAuthenticationRejected

    class RejectedLoginHandler:
        async def execute(self, _command):
            return LoginRejectedOutcome()

    class ActionContainer:
        def __init__(self):
            self.commits = 0
            self.handler = RejectedLoginHandler()

        def __call__(self, *, scope, context=None):
            assert scope is Scope.ACTION
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, dependency):
            if dependency is UnitOfWork:
                return self
            if dependency is LoginHandler:
                return self.handler
            raise AssertionError(f"Unexpected dependency: {dependency}")

        async def run(self, action):
            value = await action()
            self.commits += 1
            return value

    container = ActionContainer()
    facade = IdentityFacade(container, RequestCredentials(), IDENTITY_HANDLERS)
    result = asyncio.run(facade.execute(LoginCommand(username="alice", password="wrong")))

    assert result.is_fail
    assert isinstance(result.failure.error, SessionAuthenticationRejected)
    assert container.commits == 1


def test_csrf_pydantic_result_keeps_facade_string_contract(monkeypatch) -> None:
    import identity.infra.facade as facade_module

    facade = IdentityFacade(
        object(),
        RequestCredentials(identity=SessionCredentials("signed-session-token")),
        IDENTITY_HANDLERS,
    )

    async def resolve_principal(_token):
        return AuthenticatedPrincipal(uuid4(), uuid4())

    class Authority:
        async def authenticate(self, *_args, **_kwargs):
            return AuthenticatedPrincipal(uuid4(), uuid4())

        async def authorization_facts(self, *_args, **_kwargs):
            return object()

    class Action:
        async def get(self, dependency):
            return Authority()

    class CsrfMediator:
        def __init__(self, *_args):
            pass

        async def execute(self, _command):
            return RecoverCsrfResult(token="rotated-csrf-token")

    async def execute_action(_container, action, _context=None):
        return await action(Action())

    async def allow_authorization(*_args, **_kwargs):
        return None

    monkeypatch.setattr(facade, "_resolve_principal", resolve_principal)
    monkeypatch.setattr(facade_module, "Mediator", CsrfMediator)
    monkeypatch.setattr(facade_module, "execute_in_action", execute_action)
    monkeypatch.setattr(facade_module, "require_authorized", allow_authorization)
    result = asyncio.run(facade.recover_csrf())

    assert result.is_ok
    assert result.value == "rotated-csrf-token"


def test_authenticated_principal_is_action_context_and_does_not_leak_between_actions():
    backend = BackendSettings(
        environment="test",
        token_pepper="unit-test-context-pepper-" * 2,
        resource_key_id="test",
        docker_url="unix:///tmp/docker.sock",
        postgres_image="postgres:16",
        postgres_version="16",
        advertised_host="localhost",
        local_provider_enabled=False,
        opa_url="http://localhost:8181",
        github_api_url="https://api.github.com",
    )
    database = DatabaseSettings(
        database_url="postgresql+psycopg://localhost/test",
        database_connect_timeout=1,
        database_pool_size=2,
        database_max_overflow=1,
        database_pool_timeout=1,
        database_pool_recycle_seconds=1,
    )
    api = APISettings(
        title="test",
        version="0",
        description="",
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        allowed_origins=("http://localhost",),
        trusted_hosts=(),
        cookie_secure=False,
    )
    container = make_api_container(backend, database, api_settings=api)

    async def verify() -> None:
        repositories = await container.get(GitHubRepositoryReader)
        workflows = await container.get(GitHubWorkflowReader)
        deployments = await container.get(GitHubDeploymentReader)
        assert isinstance(repositories, GitHubPullRequests)
        assert isinstance(workflows, GitHubWorkflows)
        assert isinstance(deployments, GitHubDeployments)

        first = AuthenticatedPrincipal(uuid4(), uuid4())
        second = AuthenticatedPrincipal(uuid4(), uuid4())
        async with container() as request_scope:
            async with request_scope(
                context={AuthenticatedPrincipal: first}, scope=Scope.ACTION
            ) as first_action:
                first_handler = await first_action.get(GetProfileHandler)
                assert first_handler.principal is first
            async with request_scope(
                context={AuthenticatedPrincipal: second}, scope=Scope.ACTION
            ) as second_action:
                second_handler = await second_action.get(GetProfileHandler)
                assert second_handler.principal is second

    try:
        asyncio.run(verify())
    finally:
        asyncio.run(container.close())
