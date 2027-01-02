# Data model

Selected PostgreSQL relationships are shown below. Columns and constraints are intentionally
omitted; [Hub SQLAlchemy persistence](../../backend/src/hub/infra/persistence/) and
[Backend migrations](../../backend/migrations/) are authoritative.

## Identity and organization membership

```mermaid
erDiagram
    users ||--o{ sessions : owns
    users ||--o{ organization_memberships : joins
    organizations ||--o{ organization_memberships : includes
    organizations ||--o{ organization_invitations : invites
    users ||--o{ organization_invitations : receives
    users ||--o{ memberships : project_role
    projects ||--o{ memberships : contains
    organizations ||--o{ projects : owns
    organizations ||--o{ customer_vps : owns
    beta_invitations {
        uuid id PK
        string username
        string token_digest
        datetime expires_at
        datetime accepted_at
    }
```

Identity owns users, browser sessions, login throttling, password setup, and beta invitations.
Organization and project membership are Hub records. Organization membership is required but does
not itself grant project access.

## Projects and repositories

```mermaid
erDiagram
    projects ||--o{ platform_connectors : authorizes
    platform_connectors ||--o{ connected_repositories : exposes
    projects ||--o{ connected_repositories : contains
    connected_repositories ||--o{ repository_accesses : grants
    memberships ||--o{ repository_accesses : qualifies
    projects ||--o| project_onboardings : tracks
    connected_repositories ||--o{ source_preparations : inspects
```

Composite constraints preserve project, organization, and repository isolation. A disconnected
connector does not erase repository identity or delivery history; repository access must be granted
again after reconnection.

## Services and environments

```mermaid
erDiagram
    projects ||--o{ project_environments : defines
    projects ||--o{ services : owns
    connected_repositories ||--o{ services : sources
    project_environments ||--o{ environment_instances : creates
    services ||--o{ active_service_releases : releases
    project_environments ||--o{ active_service_releases : targets
    deployments ||--o{ active_service_releases : activates
```

Environment definitions distinguish persistent destinations from ephemeral preview instances.
Instances and resources are separate lifecycles; expiration cleanup cannot delete persistent
environment infrastructure.

## Builds and deployments

```mermaid
erDiagram
    projects ||--o{ builds : owns
    connected_repositories ||--o{ builds : source
    builds ||--o{ deployments : produces
    projects ||--o{ deployments : owns
    project_environments o|--o{ deployments : persistent_target
    environment_instances o|--o{ deployments : ephemeral_target
```

Each deployment has zero or one FK to each target type, and the database check constraint requires
exactly one of those two references. Builds and deployments pin accepted source/configuration and
artifact identity. External GitHub
workflow records are queried from GitHub; they are not duplicated as local provider-run tables.
Execution logs are separate bounded tables. A service's active release changes only after an
accepted successful deployment. Each deployment targets either a persistent project environment or
an ephemeral environment instance, never both.

## Resources and operations

```mermaid
erDiagram
    projects ||--o{ resources : owns
    project_environments o|--o{ resources : associates
    users ||--o{ resources : requests
    resources ||--o{ operations : tracks
    resources ||--o| reservations : reserves
    resources ||--o| resource_secrets : protects
    resources ||--o{ idempotency_records : references
    operations ||--o{ idempotency_records : references
    organizations ||--o{ customer_vps : owns
    customer_vps ||--o{ customer_vps_verifications : verifies
    customer_vps ||--o{ customer_vps_configurations : configures
```

Resources retain lifecycle and provider state; operations persist durable execution. Quota budgets,
reservations, idempotency, encrypted credentials, and provider reconciliation state support their
separate invariants.

## Transactional outbox

```mermaid
erDiagram
    outbox_messages {
        uuid id PK
        string topic
        jsonb payload
        string status
        datetime available_at
        int attempt_count
        uuid claim_token
        datetime claim_expires_at
        datetime published_at
    }
```

An outbox payload may contain an operation or aggregate identifier, but the outbox row has no
foreign key to that business record. Required business state and outbox messages are committed in
one transaction; provider effects are executed later.
