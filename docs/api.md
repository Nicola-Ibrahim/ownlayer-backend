# API guide

## Overview

The Ownlayer HTTP API is a browser-facing, versioned JSON API. Its base URL in local
development is `http://127.0.0.1:8000/api/v1`. The generated OpenAPI document is available at
`/openapi.json`; Swagger UI is at `/docs` (and ReDoc at `/redoc`) when enabled by API settings.
The OpenAPI document is the authoritative endpoint and schema reference.

Operations are grouped by capability: Identity, organizations, projects, source control,
infrastructure, onboarding, delivery, environments, catalog, resources, services, and health.
Protected application requests use the Identity and Hub Facades. Health endpoints live under
`/health` outside the versioned API path.

```mermaid
sequenceDiagram
    actor Browser
    participant API as FastAPI boundary
    participant Identity as IdentityFacade
    participant Hub as HubFacade
    participant OPA
    Browser->>API: POST /auth/login
    API->>Identity: LoginCommand
    Identity-->>API: session result and CSRF token
    API-->>Browser: HTTP-only session cookie and CSRF token
    Browser->>API: Protected request (cookie, Origin, CSRF on writes)
    API->>Hub: Command or Query with request credentials
    Hub->>OPA: Authorization decision using trusted facts
    OPA-->>Hub: Allow or deny
    Hub-->>API: Result
    API-->>Browser: HTTP response
```

## Authentication and scope

The browser authenticates with the `devops_session` HTTP-only cookie returned by
`POST /api/v1/auth/login`. Login returns a CSRF token in its JSON response. A browser may recover
the token with `POST /api/v1/me/browser/csrf` while presenting its existing session cookie.
Every authenticated `POST`, `PUT`, `PATCH`, and `DELETE` request must send the token in
`X-CSRF-Token` and an allowed `Origin`. Reads use the cookie without a CSRF header. Bearer tokens
are not an API authentication mechanism.

```bash
ORIGIN=http://127.0.0.1:8000
BASE="$ORIGIN/api/v1"

curl -sS -c ownlayer.cookies -H 'Origin: http://localhost:3000' \
  -H 'Content-Type: application/json' \
  -d '{"username":"developer@example.test","password":"replace-me"}' \
  "$BASE/auth/login" > login.json
CSRF_TOKEN=$(jq -r '.csrf_token' login.json)
```

Organization routes take `organization_id` where the action belongs to an organization. Project
routes take `project_id` and keep repositories, environments, resources, builds, and deployments
inside that project scope. Include the relevant parent identifier even when a child has its own
ID; the server checks the relationship and applies its existing authorization policy. A missing
or out-of-scope object is not exposed as an object from another tenant.

## Requests, responses, and errors

Request and response bodies are JSON unless an endpoint documents another media type. Request
models reject unknown fields. Timestamps are ISO 8601 and timezone-aware where the resource
requires a point in time. Secrets and connection strings are returned only by the specific
no-store credential endpoint.

Completed synchronous creation returns `201 Created` with its representation. Successful
removal with no response body returns `204 No Content`. Durable work returns `202 Accepted` with
an accepted-operation representation and, where provided, a `Location` header for status
retrieval. `202` means the request was accepted; it does not mean the external or infrastructure
work has completed.

Errors use one response shape:

```json
{
  "code": "invalid_request",
  "message": "Request validation failed",
  "request_id": "d53f5c2e-39da-4a56-a9d5-573e7f27b8e4",
  "details": [{"location": ["body", "name"], "code": "string_too_short"}]
}
```

`details` is optional. Treat `code` as the machine-readable value and `message` as safe
diagnostic text. Validation failures use `422`; malformed cursors use `400`; invalid state,
revision, and idempotency conflicts use `409`; rate-limited login requests use `429`; unavailable
dependencies use `503`. The API returns a request ID in both the error body and `X-Request-ID`.
API responses, including errors, are marked `Cache-Control: no-store`.

```mermaid
sequenceDiagram
    actor Browser
    participant API as FastAPI route
    participant Facade as HubFacade
    participant Mediator
    participant Handler
    participant Domain
    participant Repo as Persistence adapter
    Browser->>API: GET or synchronous write
    API->>Facade: Query or Command
    Facade->>Mediator: Authorized dispatch in ACTION scope
    Mediator->>Handler: Dispatch
    Handler->>Domain: Load/create and apply domain behavior
    Handler->>Repo: Read or persist state
    Repo-->>Handler: Result
    Handler-->>Facade: Application result
    Facade-->>API: Result and transaction completion
    API-->>Browser: 200, 201, or 204 response
```

The shared cursor format is opaque. Cursor-paginated routes accept `cursor` and `limit` (default
50, maximum 100) and return `items` plus `next_cursor`. An absent `next_cursor` means there is no
next page. The current cursor-paginated collections are browser sessions, environment instances,
resources, builds, managed deployments, organizations, organization members, organization
invitations, projects, project members, connected repositories, repository members, organization
servers, project services, available GitHub repositories, repository branches, pull requests,
workflow definitions, workflow runs, GitHub deployments, source-control connectors, Terraform
stacks, and Terraform runs. Bounded collections such as the hosting blueprint catalog and one
workflow's log archive remain unpaginated. Other collection response shapes are shown in OpenAPI
and should not be assumed to share the cursor-page wrapper.

Paginated collections return an object rather than a top-level array. This applies to
`GET /organizations`, `GET /organizations/{organization_id}/members`, `GET /projects`,
`GET /projects/{project_id}/members`, `GET /organizations/{organization_id}/servers`,
`GET /projects/{project_id}/services`, `GET /projects/{project_id}/builds`,
`GET /projects/{project_id}/deployments`, `GET /projects/{project_id}/repositories`,
`GET /projects/{project_id}/repositories/{repository_id}/members`, and
`GET /organization-invitations`, `GET /projects/{project_id}/connectors`,
`GET /projects/{project_id}/connectors/{connector_id}/repositories/available`,
`GET /projects/{project_id}/repositories/{repository_id}/branches`,
`GET /projects/{project_id}/repositories/{repository_id}/pull-requests`,
`GET /projects/{project_id}/repositories/{repository_id}/workflows`,
`GET /projects/{project_id}/repositories/{repository_id}/workflow-runs`, and
`GET /projects/{project_id}/repositories/{repository_id}/provider-deployments`,
`GET /organizations/{organization_id}/terraform-stacks`, and
`GET /organizations/{organization_id}/terraform-stacks/{stack_id}/runs` in addition to the earlier
cursor-page routes. Existing array-based clients must read the collection from `items` and request
the next page with `next_cursor`.

## Idempotency

Supported commands accept `Idempotency-Key`. Reuse the same key and identical request when
retrying after a timeout or lost response. Replaying a completed admission returns the original
operation identity and marks `replayed`; reusing the key with a different request returns
`409` with code `idempotency_conflict`. A new key represents a new command. The key must be
1–128 characters from `A-Z`, `a-z`, digits, `.`, `_`, `:`, or `-`.

Resource requests, build requests and retries, and managed deployment requests and promotions use
idempotency keys. See each operation in OpenAPI for the exact required header.

## Asynchronous operations and SSE

A `202` response can include a status URL and an event URL. Fetch the status URL for the latest
committed representation. The SSE endpoint sends an initial snapshot and subsequent committed
snapshots; a terminal status closes the stream. `Last-Event-ID` accepts the opaque revision from
an earlier event when reconnecting. Reconnects may skip intermediate states, so fetch the status
URL after reconnect if the client needs a current representation. Authorization is checked while
the stream is polled, and access revocation ends further delivery.

```mermaid
sequenceDiagram
    actor Browser
    participant API as FastAPI route
    participant Hub as HubFacade and handler
    participant DB as PostgreSQL
    participant WorkerDB as Worker PostgreSQL
    participant Relay as API command relay
    participant RabbitMQ as RabbitMQ
    participant ResultRelay as Worker result relay
    participant ResultConsumer as Backend result consumer
    participant TaskIQ
    participant Worker as Subscriber and execution handler
    participant Provider as Provider adapter
    Browser->>API: POST resource request
    API->>Hub: Authorized command
    Hub->>DB: Resource + operation + outbox in one ACTION transaction
    DB-->>API: Commit
    API-->>Browser: 202 Accepted with status/events URLs
    Relay->>DB: Claim committed outbox message
    Relay->>RabbitMQ: Confirm and route message
    RabbitMQ->>TaskIQ: Deliver queue message
    TaskIQ->>Worker: Invoke subscriber
    Worker->>Provider: Execute provisioning
    Provider-->>Worker: Execution outcome
    Worker->>WorkerDB: Persist execution outcome and result outbox atomically
    ResultRelay->>WorkerDB: Claim committed result
    ResultRelay->>RabbitMQ: Confirm and route trusted result
    RabbitMQ->>ResultConsumer: Deliver result queue message
    ResultConsumer->>DB: Apply Backend status projection
```

```mermaid
sequenceDiagram
    actor Browser
    participant API as FastAPI
    participant Facade as HubFacade
    participant DB as PostgreSQL
    participant Stream as SSE endpoint
    Browser->>API: POST /projects/{project_id}/resources
    API->>Facade: RequestResourceCommand
    Facade->>DB: Commit resource, operation, and outbox message
    API-->>Browser: 202 + Location + status_url + events_url
    Browser->>API: GET status_url
    API-->>Browser: Current operation snapshot
    Browser->>Stream: GET events_url (Last-Event-ID on reconnect)
    Stream-->>Browser: operation.snapshot / operation.terminal
```

### Create a resource and follow its operation

First read `GET /api/v1/projects/{project_id}/catalog` and use an available template, target, and
size ID. Replace the sample IDs below with values from that response and a real project and
environment. Keep the request JSON and idempotency key together so a retry is identical.

```bash
PROJECT_ID=cc1a4e7a-90bd-4c35-9299-bf8adf8fe330
RESOURCE_REQUEST='{"environment_id":"c2b45eda-153c-4288-9520-b30c4a3449b2","version":"postgres-16","display_name":"temporary-integration-db","template_id":"postgres","target_id":"local-docker","size_id":"small","ttl_seconds":3600}'

curl -sS -D accepted.headers -o accepted.json -b ownlayer.cookies \
  -H 'Origin: http://localhost:3000' \
  -H "X-CSRF-Token: $CSRF_TOKEN" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: temp-db-ci-42' -d "$RESOURCE_REQUEST" \
  "$BASE/projects/$PROJECT_ID/resources"
```

The response is `202 Accepted` and includes `resource_id`, `operation_id`, `status`, `status_url`,
`events_url`, and `replayed`. `Location` points to the resource operation status URL.

```bash
STATUS_URL=$(jq -r '.status_url' accepted.json)
EVENTS_URL=$(jq -r '.events_url' accepted.json)
curl -sS -b ownlayer.cookies "$ORIGIN$STATUS_URL"
curl -N -b ownlayer.cookies "$ORIGIN$EVENTS_URL"
```

For browser clients, same-origin `EventSource` sends the session cookie automatically. On a
reconnect, send the last event's `id` as `Last-Event-ID`. The event ID is an opaque SHA-256
revision, not the operation UUID. Persist `status_url`/`events_url` with the accepted response,
or recover current-operation links from `GET /api/v1/projects/{project_id}/resources/{resource_id}`
when available.

To delete a resource, call `DELETE /api/v1/projects/{project_id}/resources/{resource_id}` with
the CSRF headers. Deletion returns `202 Accepted` with the same status/event link shape; follow
those links until the operation is terminal.

To retry resource admission after an uncertain network result, repeat the original POST exactly
with the same key:

```bash
curl -i -b ownlayer.cookies -H 'Origin: http://localhost:3000' \
  -H "X-CSRF-Token: $CSRF_TOKEN" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: temp-db-ci-42' -d "$RESOURCE_REQUEST" \
  "$BASE/projects/$PROJECT_ID/resources"
```

If the payload matches, Ownlayer returns the accepted operation already associated with that key.
If the payload differs, resolve the `409 idempotency_conflict`; do not change the body under the
same key.

## Compatibility and versioning

The versioned API path is `/api/v1`. Additive optional response fields and new capabilities may
be introduced without changing existing operations. Clients should ignore unknown response
fields, use documented status codes and machine-readable error codes, and avoid depending on
undocumented fields or generated implementation names. Changes to paths, methods, required
headers, required request fields, or response semantics require an explicit compatibility review.
Stable OpenAPI operation IDs are retained for generated clients.
