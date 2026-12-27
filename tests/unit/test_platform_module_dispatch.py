"""The platform contract has one explicit and resolvable binding per message."""

import asyncio
from uuid import UUID

from dishka import Scope
from handler_registries import HUB_HANDLERS
from sqlalchemy.ext.asyncio import AsyncSession

from api.composition import make_api_container
from backend_settings import BackendSettings
from hub.application.interfaces.delivery import (
    BuildLogReader,
    BuildRepository,
    DeploymentLogReader,
    DeploymentReader,
    DeploymentRepository,
)
from hub.application.interfaces.environments import (
    EnvironmentInstanceReader,
    EnvironmentInstanceRepository,
)
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.interfaces.projects import ProjectMembershipRepository, ProjectRepository
from hub.application.interfaces.resources import ResourceRepository
from hub.application.organizations.list_my_organization_invitations import (
    OrganizationInvitationReader,
)
from hub.application.organizations.list_organization_members import OrganizationMembersReader
from hub.application.organizations.list_organizations import OrganizationListReader
from hub.application.projects.bootstrap_project_admin import BootstrapProjectAdminCommand
from hub.application.projects.get_project import GetProjectReader
from hub.application.projects.list_project_members import ListProjectMembersReader
from hub.application.projects.list_projects import ListProjectsReader
from hub.application.resources.get_database_connection import (
    GetDatabaseConnectionHandler,
)
from hub.application.resources.list_resources import (
    ListResourcesHandler,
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

                for ports in (
                    (BuildRepository, BuildLogReader),
                    (DeploymentRepository, DeploymentReader, DeploymentLogReader),
                    (EnvironmentInstanceRepository, EnvironmentInstanceReader),
                    (ProjectRepository, GetProjectReader, ListProjectsReader),
                    (
                        OrganizationRepository,
                        OrganizationListReader,
                        OrganizationInvitationReader,
                        OrganizationMembersReader,
                    ),
                    (ProjectMembershipRepository, ListProjectMembersReader),
                ):
                    resolved = [await scope.get(port) for port in ports]
                    assert all(repository is resolved[0] for repository in resolved[1:])

                repository = await scope.get(ResourceRepository)
                reader = await scope.get(ResourceReader)
                request_resource = await scope.get(RequestResourceHandler)
                assert request_resource._operation.repository is repository
                for handler in (RenewResourceLeaseHandler, GetDatabaseConnectionHandler):
                    assert (await scope.get(handler)).repository is repository
                assert isinstance(
                    (await scope.get(ListResourcesHandler)).repository, ResourceReader
                )
                assert (await scope.get(GetDatabaseConnectionHandler)).reader is reader
                handlers = (
                    *(registration.handler_type for registration in HUB_HANDLERS.handlers.values()),
                )
                for handler in handlers:
                    assert isinstance(await scope.get(handler), handler)
                await (await scope.get(AsyncSession)).close()
        finally:
            await container.close()

    asyncio.run(verify())
