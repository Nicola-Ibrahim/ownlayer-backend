# API execution map

This map records the normalized resource, build, deployment, and customer-server routes. API functions construct the listed message and dispatch it through `HubFacade`; the mediator resolves the matching handler. Authorization actions are application message metadata and remain independent of URL paths. Provider deployments are external GitHub records and use provider-specific handlers.

Paths below omit the common `/api/v1` prefix.

## Catalog and repository discovery

| HTTP operation | API function | Message | Handler | Authorization action |
|---|---|---|---|---|
| `GET /projects/{project_id}/catalog` | `list_resource_catalog` | `ListCatalogQuery` | `ListCatalogHandler` | `resources.catalog.list` |
| `GET /projects/{project_id}/connectors/{connector_id}/repositories/available` | `list_available_repositories` | `ListAvailableRepositoriesQuery` | `ListAvailableRepositoriesHandler` | `source_control.repositories.available.list` |

## Organization invitations

| HTTP operation | API function | Message | Handler | Authorization action |
|---|---|---|---|---|
| `GET /organization-invitations` | `list_my_organization_invitations` | `ListMyOrganizationInvitationsQuery` | `ListMyOrganizationInvitationsHandler` | `organizations.invitations.list` |
| `POST /organization-invitations/{invitation_id}/accept` | `accept_organization_invitation` | `AcceptOrganizationInvitationCommand` | `AcceptOrganizationInvitationHandler` | `organizations.invitations.accept` |

## Resources

| HTTP operation | API function | Message | Handler | Authorization action |
|---|---|---|---|---|
| `POST /projects/{project_id}/resources` | `request_resource` | `RequestResourceCommand` | `RequestResourceHandler` | `resources.request` |
| `GET /projects/{project_id}/resources` | `list_resources` | `ListResourcesQuery` | `ListResourcesHandler` | `resources.list` |
| `GET /projects/{project_id}/resources/{resource_id}` | `get_resource` | `GetResourceQuery` | `GetResourceHandler` | `resources.get` |
| `DELETE /projects/{project_id}/resources/{resource_id}` | `delete_resource` | `DeleteResourceCommand` | `DeleteResourceHandler` | `resources.delete` |
| `POST /projects/{project_id}/resources/{resource_id}/renew` | `renew_resource_lease` | `RenewResourceLeaseCommand` | `RenewResourceLeaseHandler` | `resources.lease.renew` |
| `POST /projects/{project_id}/resources/{resource_id}/connection` | `get_database_connection` | `GetDatabaseConnectionQuery` | `GetDatabaseConnectionHandler` | `resources.database.connection.get` |
| `GET /projects/{project_id}/resources/{resource_id}/endpoint` | `get_virtual_machine_endpoint` | `GetVirtualMachineEndpointQuery` | `GetVirtualMachineEndpointHandler` | `resources.virtual_machines.endpoint.get` |
| `GET /projects/{project_id}/resource-operations/{operation_id}` | `get_resource_operation` | `GetResourceOperationQuery` | `GetResourceOperationHandler` | `resources.operations.get` |
| `GET /projects/{project_id}/resource-operations/{operation_id}/events` | `stream_resource_operation_events` | `GetResourceOperationQuery` per authorization/poll | `GetResourceOperationHandler` per poll | `resources.operations.get` |

Resource operation status and event routes intentionally share one query and authorization action. The operation query is project-scoped and retains access to its owning resource after deletion for operation history.

## Builds

| HTTP operation | API function | Message | Handler | Authorization action |
|---|---|---|---|---|
| `GET /projects/{project_id}/builds` | `list_builds` | `ListBuildsQuery` | `ListBuildsHandler` | `delivery.builds.list` |
| `POST /projects/{project_id}/builds` | `request_build` | `RequestBuildCommand` | `RequestBuildHandler` | `delivery.builds.request` |
| `GET /projects/{project_id}/builds/{build_id}` | `get_build` | `GetBuildQuery` | `GetBuildHandler` | `delivery.builds.get` |
| `POST /projects/{project_id}/builds/{build_id}/cancel` | `cancel_build` | `CancelBuildCommand` | `CancelBuildHandler` | `delivery.builds.cancel` |
| `POST /projects/{project_id}/builds/{build_id}/retry` | `retry_build` | `RetryBuildCommand` | `RetryBuildHandler` | `delivery.builds.retry` |
| `GET /projects/{project_id}/builds/{build_id}/logs` | `get_build_logs` | `GetBuildLogsQuery` | `GetBuildLogsHandler` | `delivery.builds.get` |
| `GET /projects/{project_id}/builds/{build_id}/events` | `stream_build_events` | `GetBuildQuery` per poll | `GetBuildHandler` per poll | `delivery.builds.get` |

Collection filtering and creation identify a repository explicitly. Detail, action, log, and event messages use the project and build identifiers; trusted authorization facts resolve the build's repository before dispatch.

## Ownlayer deployments and provider deployments

| HTTP operation | API function | Message | Handler | Authorization action |
|---|---|---|---|---|
| `GET /projects/{project_id}/deployments` | `list_deployments` | `ListDeploymentsQuery` | `ListDeploymentsHandler` | `delivery.deployments.list` |
| `POST /projects/{project_id}/deployments` (`kind=preview`) | `request_deployment` | `RequestPreviewDeploymentCommand` | `RequestPreviewDeploymentHandler` | `delivery.deployments.request` |
| `POST /projects/{project_id}/deployments` (`kind=persistent`) | `request_deployment` | `RequestPersistentDeploymentCommand` | `RequestPersistentDeploymentHandler` | `delivery.deployments.request` |
| `GET /projects/{project_id}/deployments/{deployment_id}` | `get_deployment` | `GetDeploymentQuery` | `GetDeploymentHandler` | `delivery.deployments.get` |
| `DELETE /projects/{project_id}/deployments/{deployment_id}` | `delete_deployment` | `DeleteDeploymentCommand` | `DeleteDeploymentHandler` | `delivery.deployments.delete` |
| `POST /projects/{project_id}/deployments/{deployment_id}/promote` | `promote_deployment` | `PromoteDeploymentCommand` | `PromoteDeploymentHandler` | `delivery.deployments.promote` |
| `GET /projects/{project_id}/deployments/{deployment_id}/logs` | `get_deployment_logs` | `GetDeploymentLogsQuery` | `GetDeploymentLogsHandler` | `delivery.deployments.get` |
| `GET /projects/{project_id}/deployments/{deployment_id}/events` | `stream_deployment_events` | `GetDeploymentQuery` per poll | `GetDeploymentHandler` per poll | `delivery.deployments.get` |
| `GET /projects/{project_id}/repositories/{repository_id}/provider-deployments` | `list_provider_deployments` | `ListProviderDeploymentsQuery` | `ListProviderDeploymentsHandler` | `delivery.provider_deployments.list` |
| `GET /projects/{project_id}/repositories/{repository_id}/provider-deployments/{deployment_id}` | `get_provider_deployment` | `GetProviderDeploymentQuery` | `GetProviderDeploymentHandler` | `delivery.provider_deployments.get` |

Preview and persistent requests share the HTTP collection endpoint but use distinct validated body variants and handlers. Provider records remain a separate GitHub integration capability with repository-scoped identifiers.

## GitHub workflow execution

These are retained because they inspect or operate workflows executed by the connected GitHub repository. They do not invoke Ownlayer's build or deployment execution.

| HTTP operation | API function | Message | Handler | Authorization action |
|---|---|---|---|---|
| `GET /projects/{project_id}/repositories/{repository_id}/workflows` | `list_workflows` | `ListWorkflowsQuery` | `ListWorkflowsHandler` | `delivery.workflows.list` |
| `GET /projects/{project_id}/repositories/{repository_id}/workflow-runs` | `list_workflow_runs` | `ListWorkflowRunsQuery` | `ListWorkflowRunsHandler` | `delivery.workflow_runs.list` |
| `GET /projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}` | `get_workflow_run` | `GetWorkflowRunQuery` | `GetWorkflowRunHandler` | `delivery.workflow_runs.get` |
| `GET /projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/logs` | `get_workflow_logs` | `GetWorkflowLogsQuery` | `GetWorkflowLogsHandler` | `delivery.workflow_runs.logs.get` |
| `POST /projects/{project_id}/repositories/{repository_id}/workflows/{workflow_id}/dispatch` | `trigger_workflow` | `TriggerWorkflowCommand` | `TriggerWorkflowHandler` | `delivery.workflows.trigger` |
| `POST /projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/retry` | `retry_workflow` | `RetryWorkflowCommand` | `RetryWorkflowHandler` | `delivery.workflow_runs.retry` |
| `POST /projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/cancel` | `cancel_workflow` | `CancelWorkflowCommand` | `CancelWorkflowHandler` | `delivery.workflow_runs.cancel` |

## Customer servers

| HTTP operation | API function | Message | Handler | Authorization action |
|---|---|---|---|---|
| `POST /organizations/{organization_id}/servers` | `register_server` | `RegisterServerCommand` | `RegisterServerHandler` | `infrastructure.servers.register` |
| `GET /organizations/{organization_id}/servers` | `list_servers` | `ListServersQuery` | `ListServersHandler` | `infrastructure.servers.list` |
| `GET /organizations/{organization_id}/servers/{server_id}` | `get_server` | `GetServerQuery` | `GetServerHandler` | `infrastructure.servers.read` |
| `POST /organizations/{organization_id}/servers/{server_id}/verification` | `verify_server` | `VerifyServerCommand` | `VerifyServerHandler` | `infrastructure.servers.verify` |
| `GET /organizations/{organization_id}/servers/{server_id}/verification` | `get_server_verification` | `GetServerVerificationQuery` | `GetServerVerificationHandler` | `infrastructure.servers.read` |
| `POST /organizations/{organization_id}/servers/{server_id}/configuration` | `configure_server` | `ConfigureServerCommand` | `ConfigureServerHandler` | `infrastructure.servers.configure` |
| `GET /organizations/{organization_id}/servers/{server_id}/configuration` | `get_server_configuration` | `GetServerConfigurationQuery` | `GetServerConfigurationHandler` | `infrastructure.servers.read` |
| `DELETE /organizations/{organization_id}/servers/{server_id}` | `disconnect_server` | `DisconnectServerCommand` | `DisconnectServerHandler` | `infrastructure.servers.disconnect` |

All listed project routes are scoped at dispatch and persistence boundaries; repository-sensitive build and deployment operations retain repository-level OPA facts. Other API capabilities keep their existing command/query and handler names unless an explicit rename is recorded in [the frontend migration map](frontend-migration.md).
