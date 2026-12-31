"""The platform contract has one explicit and resolvable binding per message."""

import asyncio
from uuid import UUID

from dishka import Scope
from sqlalchemy.ext.asyncio import AsyncSession

from api.composition import make_api_container
from backend_settings import BackendSettings
from handler_registries import HUB_HANDLERS
from hub.application.interfaces.delivery import (
    ApplicationDeploymentRepository,
    ImageBuildRepository,
)
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.interfaces.projects import ProjectMembershipRepository, ProjectRepository
from hub.application.interfaces.resources import ResourceRepository
from hub.application.projects.bootstrap_project_admin import BootstrapProjectAdminCommand
from hub.application.resources.get_database_connection import GetDatabaseConnectionHandler
from hub.application.resources.list_resources import ListResourcesHandler
from hub.application.resources.renew_resource_lease import RenewResourceLeaseHandler
from hub.application.resources.request_resource_provisioning import (
    RequestResourceProvisioningHandler,
)
from hub.contracts import GitHubWebhookProcessor, HubFacade
from identity.contracts import AuthenticatedPrincipal
from shared.db.settings import DatabaseSettings


def test_every_platform_message_is_registered_once() -> None:
    registered = set(HUB_HANDLERS.handlers)
    assert len(registered) == len(HUB_HANDLERS.handlers)
    assert all(message.__module__ != "hub.application.module" for message in registered)
    assert BootstrapProjectAdminCommand in HUB_HANDLERS.handlers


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
                assert webhook_processor is hub_facade
                assert not hasattr(hub_facade, "execute_internal")

                for repository in (
                    ImageBuildRepository,
                    ApplicationDeploymentRepository,
                    EnvironmentInstanceRepository,
                    ProjectRepository,
                    OrganizationRepository,
                    ProjectMembershipRepository,
                    ResourceRepository,
                ):
                    assert await scope.get(repository) is not None

                resources = await scope.get(ResourceRepository)
                request_resource = await scope.get(RequestResourceProvisioningHandler)
                assert request_resource._operation.repository is resources
                assert (await scope.get(RenewResourceLeaseHandler)).repository is resources
                assert (await scope.get(GetDatabaseConnectionHandler)).reader is resources
                assert (await scope.get(ListResourcesHandler)).repository is resources
                for registration in HUB_HANDLERS.handlers.values():
                    handler = await scope.get(registration.handler_type)
                    assert isinstance(handler, registration.handler_type)
                await (await scope.get(AsyncSession)).close()
        finally:
            await container.close()

    asyncio.run(verify())
