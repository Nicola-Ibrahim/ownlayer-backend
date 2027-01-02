import asyncio
from uuid import UUID

from dishka import Scope

from api.composition import make_api_container
from backend_core.unit_of_work import UnitOfWork
from backend_settings import BackendSettings
from hub.application.resources.list_resources import ListResourcesHandler
from hub.application.resources.request_resource_provisioning import (  # noqa: E501
    RequestResourceProvisioningHandler,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from shared.db.settings import DatabaseSettings


def test_platform_di_binds_both_context_repositories_to_one_operation_session():
    backend_settings = BackendSettings(token_pepper="p" * 40)
    database_settings = DatabaseSettings(
        database_url="postgresql+psycopg://localhost:1/devops_hub_test"
    )
    container = make_api_container(backend_settings, database_settings)

    async def run():
        try:
            async with container() as scope:
                snapshots = []
                for _ in range(2):
                    principal = AuthenticatedPrincipal(
                        UUID("33333333-3333-4333-8333-333333333333"),
                        UUID("44444444-4444-4444-8444-444444444444"),
                    )
                    async with scope(
                        scope=Scope.ACTION,
                        context={AuthenticatedPrincipal: principal},
                    ) as action_scope:
                        request = await action_scope.get(RequestResourceProvisioningHandler)
                        read = await action_scope.get(ListResourcesHandler)
                        unit = await action_scope.get(UnitOfWork)
                        assert request._operation.repository._session is read.repository._session
                        assert read.repository._session is unit._session
                        snapshots.append(
                            (request._operation.repository, read.repository, unit._session)
                        )
                        await unit._session.close()
                assert snapshots[0][0] is not snapshots[1][0]
                assert snapshots[0][1] is not snapshots[1][1]
                assert snapshots[0][2] is not snapshots[1][2]
        finally:
            await container.close()

    asyncio.run(run())
