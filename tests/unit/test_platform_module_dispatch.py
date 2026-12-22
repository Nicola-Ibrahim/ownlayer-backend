"""The platform contract has one explicit and resolvable binding per message."""

import asyncio
from uuid import UUID

from dishka import Scope
from handler_registries import HUB_HANDLERS
from sqlalchemy.ext.asyncio import AsyncSession

from api.composition import make_api_container
from backend_settings import BackendSettings
from hub.application.interfaces.resources import ResourceRepository
from hub.application.projects.bootstrap_project_admin import BootstrapProjectAdminCommand
from hub.application.resources.list_resources import (
    ListResourcesHandler,
)
from hub.application.resources.read_connection import (
    GetDatabaseConnectionHandler,
)
from hub.application.resources.reader import ResourceReader
from hub.application.resources.renew_resource_lease import (
    RenewResourceLeaseHandler,
)
from hub.application.resources.request_resource import (  # noqa: E501
    RequestResourceHandler,
)
from hub.contracts import GitHubWebhookProcessor, HubFacade
from identity.contracts import AuthenticatedPrincipal
from shared.db.settings import DatabaseSettings


def test_every_platform_message_is_registered_once() -> None:
    registered = set(HUB_HANDLERS.commands) | set(HUB_HANDLERS.queries)
    assert len(registered) == len(HUB_HANDLERS.commands) + len(HUB_HANDLERS.queries)
    assert all(message.__module__ != "hub.application.module" for message in registered)
    assert BootstrapProjectAdminCommand in HUB_HANDLERS.commands


def test_every_platform_handler_resolves_in_operation_scope_without_database_io() -> None:
    backend_settings = BackendSettings(token_pepper="t" * 40)
    database_settings = DatabaseSettings(
        database_url="postgresql+psycopg://localhost:1/devops_hub_test"
    )

    async def verify() -> None:
        container = make_api_container(backend_settings, database_settings)
        try:
            async with (
                container() as request_scope,
                request_scope(
                    scope=Scope.ACTION,
                    context={
                        AuthenticatedPrincipal: AuthenticatedPrincipal(
                            UUID("33333333-3333-4333-8333-333333333333"),
                            UUID("44444444-4444-4444-8444-444444444444"),
                        )
                    },
                ) as scope,
            ):
                webhook_processor = await request_scope.get(GitHubWebhookProcessor)
                hub_facade = await request_scope.get(HubFacade)
                assert isinstance(webhook_processor, GitHubWebhookProcessor)
                assert not hasattr(hub_facade, "execute_internal")
                repository = await scope.get(ResourceRepository)
                reader = await scope.get(ResourceReader)
                for handler in (
                    RequestResourceHandler,
                    RenewResourceLeaseHandler,
                    GetDatabaseConnectionHandler,
                ):
                    assert (await scope.get(handler)).repository is repository
                assert isinstance(
                    (await scope.get(ListResourcesHandler)).repository, ResourceReader
                )
                assert (await scope.get(GetDatabaseConnectionHandler)).reader is reader
                handlers = (
                    *HUB_HANDLERS.commands.values(),
                    *HUB_HANDLERS.queries.values(),
                )
                for handler in handlers:
                    assert isinstance(await scope.get(handler), handler)
                await (await scope.get(AsyncSession)).close()
        finally:
            await container.close()

    asyncio.run(verify())
