# Ownlayer

Ownlayer helps individual developers and small teams deploy applications onto infrastructure they own and control. Its control plane connects source repositories, prepares reviewed hosting configuration, manages customer infrastructure, and coordinates application delivery.

**Your code. Your infrastructure. Your control.**

**Stack:** Python 3.12 · FastAPI · PostgreSQL · SQLAlchemy · Dishka · Redis · Taskiq · OPA · Docker · Terraform

## Capabilities

| Area | Capabilities |
| --- | --- |
| Identity | Accounts, password authentication, JWT-backed browser sessions and CSRF protection |
| Organizations and projects | Invitation-only team access, project ownership and environments |
| Source control | GitHub App connections, connected repositories, access and source discovery |
| Hosting | Reviewed versioned blueprints for FastAPI, PostgreSQL and customer-owned VPS hosting |
| Delivery | Customer-owned GitHub Actions, immutable OCI artifacts and development-to-production promotion |
| Infrastructure | VPS verification and configuration, optional Terraform planning, temporary resources and durable operations |

## Architecture

### System context — C4 Level 1

```mermaid
---
config:
  theme: dark
---
flowchart TB
    User["Developer / Administrator"] -->|Uses| UI["Developer Dashboard"]
    UI -->|REST API| Hub["Ownlayer<br/>Customer-owned hosting control plane"]
    Hub -->|Repository and delivery API| GitHub["GitHub"]
    Hub -->|Provision and manage resources| Docker["Docker Engine"]
    classDef boundary fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    class Hub boundary
```

The frontend is maintained separately. GitHub owns external CI/CD execution.

### Container architecture — C4 Level 2

```mermaid
---
config:
  theme: dark
---
flowchart TB
    UI["External Frontend"]
    GitHub["GitHub API"]
    Docker["Docker Engine"]
    subgraph Platform["Ownlayer"]
        API["Control Plane API<br/>FastAPI"]
        OPA["Policy Service<br/>OPA"]
        DB[("PostgreSQL<br/>Control-plane state")]
        Redis[("Redis<br/>Task broker")]
        Worker["Taskiq Worker<br/>Relay, recovery and provisioning"]
        Scheduler["Taskiq Scheduler"]
        API -->|Evaluate policies| OPA
        API -->|SQL| DB
        Scheduler -->|Enqueue periodic tasks| Redis
        Redis -->|Deliver tasks| Worker
        Worker -->|Publish operation tasks| Redis
        Worker -->|SQL| DB
    end
    UI -->|HTTP / JSON| API
    API -->|REST| GitHub
    Worker -->|Provider execution| Docker
    classDef boundary fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    class API,Worker,Scheduler boundary
```

The API contains the Identity and Hub bounded contexts. Hub authenticates browser sessions through IdentityFacade, resolves current authorization facts inside an ACTION scope, asks OPA, then dispatches through the Mediator. Workers and the scheduler run as separate processes.

### Application architecture — Component view

```mermaid
---
config:
  theme: dark
---
flowchart TB
    API["FastAPI Endpoints"]
    subgraph Composition["API Composition Root"]
        IdentityModule["IdentityModule — Dishka Provider"]
        HubModule["HubModule — Dishka Provider"]
    end
    subgraph Request["REQUEST Scope"]
        IM["IdentityFacade"]
        HM["HubFacade"]
        HM -->|Browser session authentication contract| IM
        subgraph Action["ACTION Scope — Per Operation"]
            UOW["SqlAlchemyUnitOfWork"]
            M["Mediator"]
            H["Command / Query Handler"]
            R["Repository Adapter"]
            S["AsyncSession"]
            M --> H --> R --> S
            UOW -->|Transaction control| S
        end
        IM -->|Ordinary dispatch| M
        HM -->|Authorized dispatch| M
        IM --> UOW
        HM --> UOW
    end
    Domain["Domain Model"]
    OPA["Open Policy Agent"]
    DB[("PostgreSQL")]
    API -->|Resolve from container| IM
    API -->|Resolve from container| HM
    IdentityModule -.->|Registers dependencies and handlers| IM
    HubModule -.->|Registers dependencies and handlers| HM
    IM <-->|Policy decision| OPA
    HM <-->|Policy decision| OPA
    H -->|Invoke behavior when needed| Domain
    S -->|SQL| DB
    classDef boundary fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    classDef transaction fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class IM,HM boundary
    class UOW,S transaction
```

Modules control authorization, transactions and typed results. The ACTION boundary is instantiated separately for each operation; the modules do not permanently share a session. Multi-phase Identity workflows use specialized dispatch paths.

[Architecture documentation](docs/README.md) · [Deployment](docs/infrastructure/deployment.md) · [CI/CD](docs/infrastructure/ci-cd.md)

## Getting started

Requires Docker Engine or Docker Desktop, Docker Compose v5.8.1, Bash, Python 3 and the Doppler CLI.

```sh
doppler login
doppler setup --config dev
scripts/dev.sh
```

The developer CLI disables Compose `.env` loading and injects configuration through Doppler. Pydantic validates runtime settings.

Start the complete stack directly if preferred:

```sh
doppler run -- docker compose --profile local-services --profile local-workers up -d --wait --build
```

| Command | Purpose |
| --- | --- |
| `scripts/dev.sh up` | Start the workspace |
| `scripts/dev.sh up --api-only` | Start without worker and scheduler |
| `scripts/dev.sh down` | Stop services; preserve data volumes |
| `scripts/db.sh psql` | PostgreSQL shell |
| `scripts/db.sh history` | Migration history |
| `scripts/db.sh upgrade --yes` | Apply migrations |

API documentation: <http://127.0.0.1:8000/docs> · Readiness: <http://127.0.0.1:8000/health/ready>

## Runtime and configuration

| Compose service | Responsibility |
| --- | --- |
| `api` | Control-plane HTTP API |
| `opa` | Policy evaluation |
| `postgres` | Durable control-plane state |
| `redis` | Persistent task broker |
| `outbox-relay` | Continuously publishes committed PostgreSQL outbox messages to Redis Streams |
| `task-worker` | Recovery and resource, build, deployment, environment and source-control execution |
| `infrastructure-worker` | Isolated customer VPS and Terraform execution |
| `task-scheduler` | Periodic task scheduling |
| `infrastructure-scheduler` | Periodic recovery for isolated customer infrastructure operations |
| `migrate` | Alembic schema upgrades |

The API, relay, workers, schedulers and migration services use the same backend image. PostgreSQL and Redis use persistent volumes. The relay has database and broker configuration only; customer-provider credentials are available only to the infrastructure worker that needs them.

Local provisioning requires `BACKEND_LOCAL_PROVIDER_ENABLED=true`, an installation ID, resource encryption configuration, suitable Docker access, and positive local target limits: `BACKEND_LOCAL_TARGET_MAX_RESOURCES`, `BACKEND_LOCAL_TARGET_MAX_CPU_MILLIS`, `BACKEND_LOCAL_TARGET_MAX_MEMORY_BYTES`, and `BACKEND_LOCAL_TARGET_MAX_STORAGE_BYTES`. The target quota row is initialized on the first valid resource request; an existing quota row remains authoritative and is never overwritten by application startup. Configure `BACKEND_GITHUB_WEBHOOK_SECRET` with the GitHub App webhook secret to enable signed pull request close events; verified events commit a deduplicated cleanup message to the transactional outbox, while the scheduled poller remains a recovery path. Restrict Docker daemon access to trusted operators: container environment variables may contain secrets.

Ownlayer login remains password and invitation based. GitHub is used only for repository authorization. Project administrators start the connection from the project; GitHub handles App installation and authorization, and Ownlayer verifies the callback before it records the installation. Customers never submit tokens or installation IDs. See [local GitHub App setup](docs/infrastructure/github-app-local-development.md).

## Published stack

Use an available release tag and authenticate to GHCR if needed. Supply `POSTGRES_PASSWORD`, `DATABASE_URL` and `BACKEND_TOKEN_PEPPER` through Doppler, keeping database credentials consistent.

```sh
version=v1.0.0
project=devops-hub
doppler run -- docker compose --profile local-services --profile local-workers \
  --project-name "$project" \
  --project-directory "$PWD" \
  -f "oci://ghcr.io/nicola-ibrahim/developers-hub-stack:${version}" \
  up --detach --wait --pull always --no-build --yes
```

The published OCI artifact uses immutable image digests and contains no Docker socket mounts. Its existing `developers-hub` GHCR package path and `devops-hub` Compose project name are retained for compatibility with published releases and existing installations; the product, API metadata, and current generated customer configuration use Ownlayer branding. Provider execution requires operator-supplied host configuration. Stop an existing workspace or use a distinct project and port configuration to avoid conflicts.

## Code quality

```sh
uv run ruff check src migrations tests
uv run ruff format --check src migrations tests
uv run mypy src
uv run pytest -q tests/unit
```

Integration and acceptance tests may require PostgreSQL, OPA and Docker. See [tests](tests/) and [CI](.github/workflows/ci.yml).

## CI/CD

```mermaid
---
config:
  theme: dark
---
flowchart LR
    Tag["Authorized Tag"] --> CI["CI Validation"] --> Build["Multi-Arch Build"]
    Build --> Scan["Security Scan"] --> Test["Artifact Validation"]
    Test --> Promote["Promote Verified Artifacts"] --> GHCR[("GHCR")]
    classDef success fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class Promote,GHCR success
```

Releases require a reviewed semantic version tag, configured release authorization (`RELEASE_PUBLISH_ENABLED=true`) and protected release environment. Publishing is separate from deployment; AWS mirroring is disabled. See [release pipeline](docs/infrastructure/ci-cd.md).

## Repository structure

| Path | Responsibility |
| --- | --- |
| `src/api/` | HTTP endpoints and transport contracts |
| `src/identity/` | Identity bounded context |
| `src/hub/` | Hub bounded context |
| `src/shared/` | Shared technical primitives |
| `migrations/` | Database migrations |
| `tests/` | Unit, integration and acceptance tests |
| `infrastructure/` | Hosting, policy and operational configuration |
| `scripts/` | Developer tooling |
| `docs/` | Architecture documentation |

## Status

The Hub includes project-scoped GitHub integrations, durable builds, container deployments, preview environments, database provisioning, and an optional AWS EC2 virtual-machine provider. Docker and EC2 adapters are configurable independently; EC2 is disabled by default. Resource operations, builds, and managed deployments expose bounded server-sent status streams; GitHub workflow runs remain available through scoped status and log queries. Unit and mocked-adapter tests pass, but remote Docker, registry, ingress, and AWS behavior have not been verified against live infrastructure. AWS Terraform describes an optional hosting target, not a confirmed live environment.

[Architecture documentation](docs/README.md) · [Infrastructure guide](infrastructure/README.md)
