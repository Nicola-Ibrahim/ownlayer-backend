"""The platform contract has one explicit and resolvable binding per message."""

import asyncio
from typing import get_args, get_type_hints
from uuid import UUID

from dishka import Scope
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from api.composition import make_api_container
from backend_settings import BackendSettings
from handler_registries import HUB_HANDLERS
from hub.application.delivery.deployments.complete_execution import (
    CompleteDeploymentExecutionCommand,
)
from hub.application.environments.process_pull_request_closed import (
    ProcessPullRequestClosedCommand,
)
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
from hub.infra.facade import HubFacade
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.users.deactivate_user import DeactivateUserHandler
from identity.infra.facade import IdentityFacade
from shared.db.settings import DatabaseSettings


def test_every_platform_message_is_registered_once() -> None:
    registered = set(HUB_HANDLERS.handlers)
    assert len(registered) == len(HUB_HANDLERS.handlers)
    assert all(message.__module__ != "hub.application.module" for message in registered)
    assert BootstrapProjectAdminCommand in HUB_HANDLERS.handlers
    assert CompleteDeploymentExecutionCommand in HUB_HANDLERS.handlers
    assert ProcessPullRequestClosedCommand in HUB_HANDLERS.handlers


def test_every_platform_handler_returns_a_pydantic_result() -> None:
    for registration in HUB_HANDLERS.handlers.values():
        return_type = get_type_hints(registration.handler_type.execute)["return"]
        result_types = get_args(return_type) or (return_type,)
        assert all(
            isinstance(result_type, type) and issubclass(result_type, BaseModel)
            for result_type in result_types
        ), registration.handler_type.__qualname__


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
                hub_facade = await request_scope.get(HubFacade)
                assert isinstance(hub_facade, HubFacade)
                action_hub_facade = await scope.get(HubFacade)
                action_identity_facade = await scope.get(IdentityFacade)
                deactivation = await scope.get(DeactivateUserHandler)
                assert isinstance(action_hub_facade, HubFacade)
                assert isinstance(action_identity_facade, IdentityFacade)
                assert deactivation._hub is action_hub_facade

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
