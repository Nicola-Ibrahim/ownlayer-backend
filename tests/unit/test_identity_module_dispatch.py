"""Identity CQRS discovery and trusted dispatch declarations."""

import asyncio
import importlib
from uuid import uuid4

import pytest
from dishka import Scope
from handler_registries import IDENTITY_HANDLERS

from api.composition import make_api_container
from api.settings.config import APISettings
from backend_settings import BackendSettings
from identity.application import __name__ as identity_application_package
from identity.application.authentication.login import LoginCommand
from identity.application.profile.get_profile import GetProfileHandler, GetProfileQuery
from identity.application.sessions.list_sessions import ListSessionsQuery
from identity.application.sessions.revoke_session import RevokeSessionCommand
from identity.application.users.create_user import CreateUserCommand
from identity.contracts import AuthenticatedPrincipal, IdentityServiceUnavailable
from identity.infra.facade import IdentityFacade
from shared.authorization.credentials import RequestCredentials
from shared.authorization.dispatch import authorization_action_for
from shared.authorization.interfaces import AuthorizationDenied
from shared.db.errors import DatabaseUnavailable
from shared.db.settings import DatabaseSettings
from shared.mediator import HandlerDiscovery, Query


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
