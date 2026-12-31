"""Platform application handlers leave coarse permission checks to their hosts."""

import asyncio
from uuid import uuid4

from backend_core.authorization.enforcement import authorization_action_for
from hub.application.delivery.deployments.request_persistent_application_deployment import (
    RequestPersistentApplicationDeploymentCommand,
)
from hub.application.delivery.deployments.request_preview_application_deployment import (
    RequestPreviewApplicationDeploymentCommand,
)
from hub.application.projects.create_environment import CreateProjectEnvironmentCommand
from hub.application.projects.update_environment_policy import UpdateEnvironmentPolicyCommand
from hub.application.projects.update_project import UpdateProjectCommand
from hub.application.resources.catalog import (
    ApprovedResourceCatalog,
)
from hub.application.resources.list_catalog import ListCatalogHandler, ListCatalogQuery


def test_catalog_handler_returns_catalog_without_rechecking_transport_scope() -> None:
    project_id = uuid4()

    result = asyncio.run(
        ListCatalogHandler(ApprovedResourceCatalog()).execute(
            ListCatalogQuery(project_id=project_id)
        )
    )

    assert result.project_id == project_id
    assert result.templates


def test_equivalent_project_and_deployment_commands_reuse_business_authorization_actions() -> None:
    assert {
        authorization_action_for(UpdateProjectCommand),
        authorization_action_for(CreateProjectEnvironmentCommand),
        authorization_action_for(UpdateEnvironmentPolicyCommand),
    } == {"projects.update"}
    assert {
        authorization_action_for(RequestPreviewApplicationDeploymentCommand),
        authorization_action_for(RequestPersistentApplicationDeploymentCommand),
    } == {"delivery.deployments.request"}
