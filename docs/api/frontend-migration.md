# API contract migration

This document maps the removed API paths to the canonical paths. The old paths are not retained as aliases. No frontend source package is present in this repository, so frontend callers must apply these changes in the consuming frontend before deploying this API version.

## Resources and resource operations

| Method | Removed path | Canonical path |
|---|---|---|
| GET | `/api/v1/resources/{resource_id}` | `/api/v1/projects/{project_id}/resources/{resource_id}` |
| DELETE | `/api/v1/resources/{resource_id}` | `/api/v1/projects/{project_id}/resources/{resource_id}` |
| POST | `/api/v1/resources/{resource_id}/renew` | `/api/v1/projects/{project_id}/resources/{resource_id}/renew` |
| POST | `/api/v1/resources/{resource_id}/connection` | `/api/v1/projects/{project_id}/resources/{resource_id}/connection` |
| GET | `/api/v1/operations/{operation_id}` | `/api/v1/projects/{project_id}/resource-operations/{operation_id}` |
| GET | `/api/v1/operations/{operation_id}/events` | `/api/v1/projects/{project_id}/resource-operations/{operation_id}/events` |

Resource creation and collection paths remain `/api/v1/projects/{project_id}/resources`. Accepted responses now expose the operation identifier once as `operation_id`; the duplicate `work_id` and `work_type` fields were removed. The response `Location`, `status_url`, and `events_url` point to the project-scoped operation paths above.

## Builds

| Method | Removed path | Canonical path |
|---|---|---|
| GET, POST | `/api/v1/projects/{project_id}/repositories/{repository_id}/builds` | `/api/v1/projects/{project_id}/builds` |
| GET | `/api/v1/projects/{project_id}/repositories/{repository_id}/builds/{build_id}` | `/api/v1/projects/{project_id}/builds/{build_id}` |
| POST | `/api/v1/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/cancel` | `/api/v1/projects/{project_id}/builds/{build_id}/cancel` |
| POST | `/api/v1/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/retry` | `/api/v1/projects/{project_id}/builds/{build_id}/retry` |
| GET | `/api/v1/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/logs` | `/api/v1/projects/{project_id}/builds/{build_id}/logs` |
| GET | `/api/v1/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/events` | `/api/v1/projects/{project_id}/builds/{build_id}/events` |

Build creation sends `repository_id` in the JSON body. Build collection requests send `repository_id` as a required query filter. Detail, cancel, retry, log, and event requests use the project-scoped build ID; authorization resolves the build's repository from trusted persistence facts. The API validates the repository against the project and keeps repository-level OPA authorization.

## Ownlayer and provider deployments

| Method | Removed path | Canonical path |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/repositories/{repository_id}/managed-deployments` | `/api/v1/projects/{project_id}/deployments` |
| GET | `/api/v1/projects/{project_id}/repositories/{repository_id}/managed-deployments/{deployment_id}` | `/api/v1/projects/{project_id}/deployments/{deployment_id}` |
| GET | `/api/v1/projects/{project_id}/repositories/{repository_id}/managed-deployments/{deployment_id}/logs` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/logs` |
| GET | `/api/v1/projects/{project_id}/repositories/{repository_id}/managed-deployments/{deployment_id}/events` | `/api/v1/projects/{project_id}/deployments/{deployment_id}/events` |
| POST | `/api/v1/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/deployments` | `/api/v1/projects/{project_id}/deployments` |
| POST | `/api/v1/projects/{project_id}/repositories/{repository_id}/services/{service_id}/builds/{build_id}/environments/{environment_id}/deployments` | `/api/v1/projects/{project_id}/deployments` |
| GET | `/api/v1/projects/{project_id}/repositories/{repository_id}/deployments` | `/api/v1/projects/{project_id}/repositories/{repository_id}/provider-deployments` |
| GET | `/api/v1/projects/{project_id}/repositories/{repository_id}/deployments/{deployment_id}` | `/api/v1/projects/{project_id}/repositories/{repository_id}/provider-deployments/{deployment_id}` |

Ownlayer deployment collection requests send `repository_id` as a required query filter. Detail, log, and event requests use the project-scoped deployment ID; authorization resolves its repository from trusted persistence facts. `POST /deployments` accepts a validated JSON variant: `kind: "preview"` includes repository, build, environment-instance, and preview configuration fields; `kind: "persistent"` includes repository, service, build, and environment-definition identifiers. The variants continue to dispatch to distinct handlers and preserve their separate domain checks. Delete and promote remain project-scoped.

Provider deployments remain repository-scoped and now use `provider-deployments`, separating external GitHub deployment records from Ownlayer-managed deployments. GitHub workflow list, dispatch, retry, cancel, run, and log routes remain repository-scoped because they operate on provider executions.

## Other path updates

| Method | Removed path | Canonical path |
|---|---|---|
| POST | `/api/v1/organizations/{organization_id}/servers/{server_id}/verify` | `/api/v1/organizations/{organization_id}/servers/{server_id}/verification` |
| POST | `/api/v1/organizations/{organization_id}/servers/{server_id}/configure` | `/api/v1/organizations/{organization_id}/servers/{server_id}/configuration` |
| POST | `/api/v1/projects/{project_id}/repositories/{repository_id}/preview-environments` | `/api/v1/projects/{project_id}/preview-environments` |
| POST | `/api/v1/projects/{project_id}/repositories/{repository_id}/source-preparations` | `/api/v1/projects/{project_id}/source-preparations` |

Preview-environment and source-preparation creation now include the validated `repository_id` in their request bodies. Their application commands still validate project/repository ownership and authorization.

## Application names

- `GetOperationQuery`, `GetOperationHandler`, and `get_operation.py` are now `GetResourceOperationQuery`, `GetResourceOperationHandler`, and `get_resource_operation.py`.
- `GetManagedDeploymentQuery` and `ListManagedDeploymentsQuery` are now `GetDeploymentQuery` and `ListDeploymentsQuery`.
- `RequestDeploymentCommand` and its handler are now `RequestPreviewDeploymentCommand` and `RequestPreviewDeploymentHandler`. `RequestPersistentDeploymentCommand` remains distinct.
- API functions now use explicit verbs for project, resource, environment-instance, session, profile, deployment, and build operations.
- Resource catalog, available repository discovery, and the caller's organization-invitation list now use explicit `list_*` API function names and stable OpenAPI operation IDs.

Authorization action identifiers remain business-oriented and independent of these HTTP paths. Project membership, repository access, ownership, and project/repository relationship checks remain enforced before handlers run and in scoped persistence operations.

At the HTTP boundary, `connector` means a project's provider authorization link. Hub currently represents that business object with its `SourceControlConnection` domain model; frontend clients should use the API's connector paths and identifiers and do not need to mirror the internal class name.
