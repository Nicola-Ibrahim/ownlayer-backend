# Data Model

[Architecture index](../README.md)

These ER diagrams show selected physical relationships, using database table names. SQLAlchemy models and migrations are authoritative for columns, constraints and nullability.

## Identity and project membership

```mermaid
---
config:
  theme: dark
---
erDiagram
    organizations ||--o{ organization_memberships : includes
    organizations ||--o{ customer_vps : manages
    customer_vps ||--o{ customer_vps_verifications : verifies
    customer_vps ||--o{ customer_vps_configurations : configures
    organizations ||--o{ projects : owns
    projects ||--o| project_onboardings : tracks
    users ||--o{ organization_memberships : joins
    users ||--o{ organization_invitations : receives
    users ||--o{ memberships : has
    projects ||--o{ memberships : contains
    users ||--o{ sessions : opens
    users ||--o{ password_setups : receives
    users {
        uuid id PK
        string username UK
        string display_name
        boolean is_active
        int security_version
        datetime created_at
    }
    organizations {
        uuid id PK
        string name
        boolean active
        int max_projects "nullable admission cap"
        int max_members "nullable admission cap"
        datetime created_at
    }
    organization_memberships {
        uuid organization_id PK, FK
        uuid user_id PK, FK
        string role
        boolean active
        datetime joined_at
    }
    organization_invitations {
        uuid id PK
        uuid organization_id FK
        uuid user_id FK
        uuid invited_by FK
        string role
        datetime expires_at
        datetime accepted_at
    }
    customer_vps {
        uuid id PK
        uuid organization_id FK
        string name
        string hostname
        int port
        string username
        string host_key_fingerprint
        string status
        int version
        datetime verified_at
        json inspection
        bytes credential_ciphertext
        string credential_key_id
    }
    customer_vps_configurations {
        uuid id PK
        uuid organization_id FK
        uuid server_id FK
        int expected_server_version
        string status
        int attempts
        int dispatch_generation
        datetime next_attempt_at
        datetime deadline_at
        uuid claim_token
        datetime claim_expires_at
        datetime completed_at
        string error_code
    }
    projects {
        uuid id PK
        uuid organization_id FK
        string name
    }
    project_onboardings {
        uuid id PK
        uuid project_id UK, FK
        uuid organization_id FK
        string stage
        int revision
        string blueprint_id
        string blueprint_version
        uuid service_id FK
        uuid development_environment_id FK
        uuid production_environment_id FK
        uuid development_server_id FK
        uuid production_server_id FK
        jsonb parameters
        int configuration_pull_request_number
        string configuration_branch
        string configuration_pull_request_url
        string configuration_head_commit_sha
        datetime completed_at
        uuid completion_deployment_id FK
    }
    memberships {
        uuid organization_id FK
        uuid user_id PK, FK
        uuid project_id PK, FK
        string role
    }
    sessions {
        uuid id PK
        uuid user_id FK
        int security_version
        datetime created_at
        datetime last_seen_at
        datetime idle_expires_at
        datetime absolute_expires_at
        datetime revoked_at
    }
    login_throttles {
        string username_digest PK
        int failed_attempts
        datetime window_started_at
        datetime locked_until
    }
    password_setups {
        uuid id PK
        uuid user_id FK
        datetime created_at
        datetime expires_at
        datetime consumed_at
        datetime invalidated_at
    }
```

Every project has exactly one organization owner. Project names are unique within that organization. Project memberships carry the same organization key and use composite foreign keys to both the owned project and organization membership. An organization invitation only grants organization membership after the invited existing account accepts; project roles remain separate, so organization membership never grants access to every project. Platform beta invitations are stored separately in Identity and create accounts only when a one-time invitation secret is redeemed.

Organizations may set independent project and member admission caps through `PUT /api/v1/organizations/{organization_id}/admission-limits`; a `null` value removes that cap. Project creation and invitation issuance lock the organization row before checking usage. Unexpired invitations reserve member seats, and invitation acceptance rechecks the cap. These controls do not replace per-project resource quotas. These nullable caps avoid imposing invented defaults on organizations.

Organization members can list active membership through `GET /api/v1/organizations/{organization_id}/members`. Only the current owner can transfer ownership through `POST /api/v1/organizations/{organization_id}/ownership/transfer`; the successor must be an active organization member. Hub locks that Identity account before the organization so a concurrent account deactivation cannot leave the organization without an active owner. The transfer promotes the successor and demotes the previous owner to administrator within the Module's single ACTION transaction.

`customer_vps` rows are scoped by an organization foreign key and unique server name. SSH credential bytes are encrypted and nullable only after management disconnection. A database check constraint ties the credential lifecycle to server status; another requires an inspection record for verified servers.

Each project receives one onboarding row atomically with project creation. Accepted blueprint selections persist the immutable blueprint ID and version, service, persistent environment, organization-owned VPS identities, DNS parameters, and verified SSH host-key fingerprints. Composite foreign keys enforce that selected services and environments belong to the project and selected servers belong to the same organization as that project. Optimistic revisions protect the version-controlled configuration pull request reference, branch, URL, and exact head commit SHA. The `configuration_accepted` stage is reached only after a project administrator's command independently verifies a current-head approval and merged GitHub pull request. The first health-verified production deployment is recorded atomically as onboarding completion and is constrained to the project's selected production environment.

## Projects and source control

```mermaid
---
config:
  theme: dark
---
erDiagram
    projects ||--o{ project_environments : defines
    organizations ||--o{ project_environments : scopes
    customer_vps o|--o{ project_environments : hosts
    projects ||--o{ platform_connectors : owns
    projects ||--o{ connected_repositories : contains
    projects ||--o{ services : deploys
    users ||--o{ platform_connectors : connects
    platform_connectors ||--o{ connected_repositories : provides
    connected_repositories ||--o{ services : sources
    users ||--o{ repository_accesses : receives
    connected_repositories ||--o{ repository_accesses : grants
    memberships ||--o{ repository_accesses : qualifies
    platform_connectors {
        uuid id PK
        uuid project_id FK
        string provider
        string account_login
        bigint account_id
        bigint installation_id
        uuid connected_by FK
        boolean connected
    }
    project_environments {
        uuid id PK
        uuid organization_id FK
        uuid project_id FK
        string name
        string lifetime
        int maximum_lifetime_seconds
        uuid customer_server_id FK
        string domain
    }
    connected_repositories {
        uuid id PK
        uuid project_id FK
        uuid connector_id FK
        string provider
        boolean connected
    }
    services {
        uuid id PK
        uuid project_id FK
        uuid repository_id FK
        string service_name
        int configuration_revision
        jsonb specification
        datetime created_at
        datetime updated_at
    }
    repository_accesses {
        uuid repository_id PK, FK
        uuid user_id PK, FK
        uuid project_id FK
        string role
    }
```

Repository access assignments carry the project identity and use composite foreign keys to both the connected repository and project membership. This prevents cross-project grants and removes assignments in the same database transaction when a project membership or repository is deleted.

Each project service has a stable identity, a connected source repository, and an incrementing configuration revision. The composite source foreign key prevents associating a repository from a different project; the project-scoped unique name prevents collisions inside one project.

Disconnecting a source-control connection clears its active installation reference but retains the verified GitHub account ID, disconnects every linked repository, revokes repository access assignments, and retains the connection and repository rows. Reconnecting matches the stable account ID even if its GitHub login changed; each repository must be deliberately reconnected and its access assignments granted again. Repository reconnect preserves the existing repository identity. Single-use authorization attempts are stored separately from persistent connection data.

GitHub installations are identified by their stable account and installation IDs while connected. App JWTs and short-lived installation tokens are minted by the GitHub adapter; user authorization tokens are used only during callback verification and are never persisted. Encryption for customer server and deployment credentials remains in place.

## Resource management

The Resource aggregate owns its opaque provider identity and endpoint lifecycle facts. Provider adapters return the verified provider identity with readiness observations; application handlers apply it through domain behavior, and persistence maps the resulting aggregate state.

Resource specifications are typed by resource kind. `DatabaseSpecification` stores the approved PostgreSQL version and capacity; `VirtualMachineSpecification` additionally pins the approved AMI ID, AMI owner, and network-profile ID. The persistence mapper records a specification discriminator and kind-specific values in the existing JSON configuration column. Legacy rows without a discriminator reconstruct as database resources; a VM worker rejects a retry whose accepted image or network profile no longer matches the configured target.

When a resource names a project environment, a composite foreign key requires that environment to belong to the same project as the resource.

Idempotency keys are unique per user, project, and route. Composite foreign keys also require the recorded resource to belong to that project and the recorded operation to belong to that resource.

Projects belong directly to organizations. They can exist before environments, repositories, services, and delivery setup are complete; onboarding and service records carry those separate lifecycle states.

```mermaid
---
config:
  theme: dark
---
erDiagram
    projects ||--o{ resources : owns
    project_environments o|--o{ resources : contains
    users ||--o{ resources : requests
    projects ||--o{ builds : owns
    connected_repositories ||--o{ builds : source
    resources ||--o{ operations : tracks
    resources ||--o| reservations : reserves
    resources ||--o| resource_secrets : protects
    resources ||--o{ idempotency_records : references
    operations ||--o{ idempotency_records : references
    resources {
        uuid id PK
        uuid project_id FK
        uuid environment_id FK
        uuid owner_id FK
        string status
        string desired_state
        int revision
        int generation
        string provider_id
        datetime created_at
        datetime expires_at
        json configuration
        json endpoint
    }
    operations {
        uuid id PK
        uuid resource_id FK
        string action
        string status
    }
    reservations {
        uuid resource_id PK, FK
    }
    builds {
        uuid id PK
        uuid project_id FK
        uuid repository_id FK
        string source_commit_sha
        string configuration_digest
        string execution_strategy
        string external_workflow_run_id
        string dockerfile_path
        string build_context
        string status
        int generation
        int version
        int attempts
        string artifact_digest
    }
```

Quota budgets, resource secrets, idempotency records, and worker recovery state are omitted for clarity. Password hashes and CSRF digests are intentionally omitted from the diagram. Persistent audit and activity history, and personal API tokens, are not part of the current schema.

In the domain model, `Resource.created_at` is derived from `ResourceLease.created_at`. The accepted maximum lease lifetime is stored with resource configuration and reconstructed as the lease's immutable limit, so later catalog changes do not alter existing resources. Password setup issuance, successful consumption, expiry, and invalidation are distinct lifecycle states.

`Resource` owns a validated endpoint as lifecycle state: only a ready resource may expose one, and requesting deletion clears it before cleanup begins. Confirmed provider absence and the absence of unresolved provider operations are required to transition to `DELETED`; the confirmation time is domain state persisted with the tombstone. The encrypted database credentials remain separate persistence state in `resource_secrets`.

## Build lifecycle domain model

The delivery domain models a build as a generation-fenced lifecycle over a fixed project, repository, execution strategy, source commit, build-configuration digest, and target architecture. Hub-managed builds require an available image-build target; customer-workflow builds pin a service configuration and persist their external run identity without holding a long-lived worker claim. OCI artifacts are accepted only when their build identity, source revision, configuration, architecture, and timestamps match. Only a successful build exposes a deployable artifact; retry increments the generation so late results from an earlier attempt are rejected. Project and repository scoped build list/get queries expose lifecycle progress and execution strategy without exposing source credentials. The build logs endpoint returns only the current generation's sanitized 64 KiB output tail; logs are stored separately from build domain state and committed atomically with the attempt transition. Managed running builds can be cancelled by revoking their database claim. Cancelling a customer workflow build persists the cancellation outbox message atomically; a worker repeatedly requests provider cancellation and persists terminal confirmation before retry is allowed. Manual retries create a new generation and persist their outbox message in the same action transaction.

Build lifecycle state and its owned immutable artifact, execution strategy, and optional external workflow run ID are persisted in `builds`. Each accepted build retains repository-relative Dockerfile and build-context paths validated against traversal and path escape. Optimistic versions and generation fencing reject stale attempts. Hub-managed claim tokens fence duplicate workers and recover expired claims; customer-owned workflow builds use versioned poll outbox messages and release the worker between observations. A composite foreign key ensures the repository belongs to the build's project. GitHub connector access is read in a short credential transaction; workflow dispatch and observation happen after it closes. Hub records success only after matching the run ID, build ID, source, configuration, and immutable image digest. Both execution strategies have unit and fake-provider coverage; neither GitHub Actions nor a managed remote Docker target has been exercised live. Operators must enforce host egress controls for managed build base-image retrieval and remote `ADD` sources.

Project environment definitions declare an explicit `ephemeral` or `persistent` lifetime. Ephemeral definitions use a one-day default and 30-day cap. Ephemeral definitions retain the bounded maximum lifetime policy; persistent definitions store no automatic lifetime. A persistent environment may be assigned one organization-owned VPS and public DNS name during blueprint selection; composite foreign keys prevent cross-organization assignment, and one VPS cannot host two environments in the same project. The policy route updates lifetime only when no environment instances or active leased resources exist. Resource admission and lifetime changes lock the environment definition in compatible order, preventing a concurrent request from attaching a leased resource while it becomes persistent. The expired-resource worker also excludes any resource attached to a persistent environment as a defensive guard. Preview creation and `EnvironmentInstance.request()` reject persistent definitions, so persistent destinations cannot accidentally enter preview expiry cleanup. Persistent service deployments pin immutable build artifacts, use distinct development and production destinations, and update the active release only after successful external workflow observation.

`DeploymentSpecification` validates repository-relative Dockerfile and build-context paths, the application port, health-check path, resource requests, supported database dependencies, opaque secret references, preview lifetime, and target identity. A preview request may persist it on the environment instance as an accepted deployment plan; build-only previews may omit it. Repository paths are checked against unsafe archive entries by the isolated build workspace.

A build-only preview becomes ready once its build and dependencies are ready, without claiming that an application endpoint is deployed. A later explicit deployment request associates a deployment with that environment and returns it to preparing until the deployment health check succeeds.

`Deployment` is the Hub-managed, generation-fenced lifecycle that pins a successful build's immutable artifact, an environment instance, and an approved target. Explicit deployment requests validate a successful build, project/repository/environment source identity, target capability, active deployment count, aggregate CPU and memory capacity, and lifetime before saving the deployment, environment association, and outbox work in one action transaction. A preview that includes an accepted deployment plan uses a durable handoff when build success and resource readiness are both confirmed; deployment creation, environment association, and generation-fenced execution scheduling occur atomically, and stable identifiers make handoff replay safe. A worker runs the digest-pinned image on a dedicated Docker HTTPS/mTLS target, attaches it to an internal-only network with operator-managed HTTPS ingress, and exposes the endpoint only after an affirmative health observation. Claim tokens and expirations fence stale provider results; retry creates a new generation, old generations remain until the replacement passes health checks, and deletion is complete only after provider absence is confirmed. `EnvironmentInstance` separately tracks one requested project environment instance, its source revision, pull-request identity, required resource/deployment identities, readiness observations, expiry, and confirmed cleanup. A preview request resolves an open pull request to its exact head commit and atomically creates the environment and build records; it may also persist a validated deployment plan. Build and resource workers record readiness in short transactions, and the plan's outbox handoff is recovered periodically if delivery is lost. Build-only previews remain supported. Project members can request cleanup; the same handler atomically schedules child database/deployment deletion and persisted worker confirmations close the environment only after each provider object is absent. A periodic database sweep starts this flow at environment expiry. A separate 60-second GitHub poll closes preview environments when their recorded pull requests are closed. Environment cleanup cancels a queued or running build in the same action transaction before it advances child cleanup; the worker heartbeat stops remote provider work after claim revocation. Builds that pass their deadline expire the environment on completion. Dependency provisioning and scoped secret resolution are implemented for the optional PostgreSQL preview dependency; live remote-provider verification remains incomplete. GitHub's externally managed deployment records are queried separately by provider-deployment use cases and do not map to this aggregate.

Deployment endpoint values are parsed as HTTPS URLs and reject credentials, invalid authorities and ports, malformed percent escapes, control characters, query strings, and fragments. Deployment and build terminal states also require provider references and start timestamps to agree; retries cannot be scheduled before the previous attempt has completed.

## Outbox reference

Customer VPS registrations are stored in `customer_vps`; the API and `SshPrivateKey` value object cap management keys at 16 KiB, and encrypted key ciphertext is bound to the row's organization and server IDs. `customer_vps_verifications` stores durable, retryable verification operations and has a composite foreign key to the same organization-owned server. A partial unique index allows only one pending or running verification per target.

```mermaid
---
config:
  theme: dark
---
flowchart LR
    Outbox[("Outbox Message")] -.->|Payload includes operation ID| Operation[("Operation Record")]
    Outbox -->|Published by relay| Broker[("Redis / Taskiq")]
```

The operation ID is carried in the message payload, not represented by a physical outbox-to-operation foreign key. External workflow and provider-deployment data is retrieved from GitHub.

Sources: [Identity models](../../src/identity/infra/persistence/models/) · [Hub models](../../src/hub/infra/persistence/models/) · [Migrations](../../migrations/)
