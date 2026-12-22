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
        Worker["Taskiq Worker<br/>Resource, delivery and source-control execution"]
        InfrastructureWorker["Isolated Taskiq Worker<br/>Customer infrastructure execution"]
        Relay["Outbox Relay"]
        Scheduler["Taskiq Scheduler"]
        InfrastructureScheduler["Infrastructure Scheduler"]
        API -->|Evaluate policies| OPA
        API -->|SQL| DB
        Scheduler -->|Enqueue periodic tasks| Redis
        InfrastructureScheduler -->|Enqueue recovery tasks| Redis
        Relay -->|Read and claim outbox| DB
        Relay -->|Publish committed messages| Redis
        Redis -->|Deliver tasks| Worker
        Redis -->|Deliver isolated tasks| InfrastructureWorker
        Worker -->|SQL| DB
        InfrastructureWorker -->|SQL| DB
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
doppler setup --project developers-hub --config dev
scripts/dev.sh
```

The developer CLI disables Compose `.env` loading and injects configuration through Doppler. Pydantic validates runtime settings.

The supported development flow uses `scripts/dev.sh`, which validates the repository's Doppler
project/config and runs Compose with `.env` loading disabled. Containers use the official Doppler
CLI entrypoint when `DOPPLER_TOKEN` is supplied. CI and deployed runtimes can inject only the
environment variables needed by each process and do not need Doppler in the image startup path.
For local containers, the entrypoint fetches only each process's allowlisted settings. The API
does not fetch build/deployment endpoint credentials, application Worker does not fetch customer
server-management keys, and Relay/Scheduler fetch only database or TaskIQ settings. Missing
required settings fail Pydantic validation. When adding an optional integration secret to Doppler,
add its name to the corresponding scope in `scripts/docker/doppler-entrypoint.sh` before enabling
that integration; these role allowlists are code-owned and no remote Doppler settings are changed
by the repository. Local Compose uses a short-lived root bootstrap with only `SETUID`, `SETGID`,
and `SETPCAP`; `setpriv` drops application processes to UID 10001 with no capabilities, so they
cannot read the bootstrap token from the init process environment.

| Command | Purpose |
| --- | --- |
| `scripts/dev.sh up` | Start the workspace |
| `scripts/dev.sh up --no-build` | Start already-built local images without rebuilding |
| `scripts/dev.sh up --infrastructure` | Start the local stack with customer infrastructure execution enabled |
| `scripts/dev.sh up --local-docker` | Use the isolated local worker profile with the host Docker socket |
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
| `worker` | Recovery and resource, build, deployment, environment and source-control execution |
| `local-docker-worker` | Explicit local-only Docker-backed resource execution profile |
| `provisioning-worker` | Isolated customer VPS and Terraform execution, using the Worker image |
| `scheduler` | Periodic task scheduling |
| `provisioning-scheduler` | Periodic recovery for isolated customer infrastructure operations |
| `migrate` | Alembic schema upgrades |

The component-owned `src/api/Dockerfile`, `src/worker/Dockerfile`, and `policies/Dockerfile` build the API, Worker, and OPA images independently. The migration job shares the API image. Worker, provisioning worker, scheduler, provisioning scheduler, and relay share one Worker image but remain separate processes. The Worker image contains Terraform, Ansible, SSH tooling, and customer templates; the API image does not. The provisioning worker uses a distinct Redis stream and is enabled with `scripts/dev.sh up --infrastructure`. PostgreSQL and Redis volumes retain the `devops-hub` project name so existing local data remains attached.

For prebuilt or immutable images, set `API_IMAGE`, `WORKER_IMAGE`, and `OPA_IMAGE` to the desired image references, then run `scripts/dev.sh up --no-build`. The script preserves those references through Doppler and Compose; all three must resolve locally or be pullable by Docker.

Local Docker-backed provisioning requires `BACKEND_LOCAL_PROVIDER_ENABLED=true`, an installation ID, resource encryption configuration, and positive local target limits. Run `scripts/dev.sh up --local-docker`; this enables the isolated `local-docker-worker` profile and scales the default Worker to zero so only one process consumes the application queue. The Docker socket is never mounted into default services. Docker Desktop uses socket group `0`. On Linux, set `DOCKER_SOCKET_GID` to the Docker socket's group ID for the command, for example `DOCKER_SOCKET_GID="$(stat -c %g /var/run/docker.sock)" scripts/dev.sh up --local-docker`. Only the isolated worker retains that supplementary group after dropping its other privileges. Restrict Docker daemon access to trusted operators because control of the socket is equivalent to host-level control. The target quota row is initialized on the first valid resource request; an existing quota row remains authoritative and is never overwritten by application startup. Configure `BACKEND_GITHUB_WEBHOOK_SECRET` with the GitHub App webhook secret to enable signed pull request close events; verified events commit a deduplicated cleanup message to the transactional outbox, while the scheduled poller remains a recovery path.

Ownlayer login remains password and invitation based. GitHub is used only for repository authorization. Project administrators start the connection from the project; GitHub handles App installation and authorization, and Ownlayer verifies the callback before it records the installation. Customers never submit tokens or installation IDs. See [local GitHub App setup](docs/infrastructure/github-app-local-development.md).

## Runtime images

Release builds publish immutable Ownlayer API, Worker, and OPA images for `linux/amd64` and `linux/arm64`. Compose is a local development and integration-test stack only. Runtime configuration remains in Doppler for local development and is never baked into an image. Production processes receive role-specific environment variables through their deployment runtime. AWS deployment is a separate lifecycle; the existing EC2 host Terraform is transitional and is not the final runtime architecture.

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
| `deployment/` | Ownlayer platform deployment and operational configuration |
| `scripts/` | Developer tooling |
| `docs/` | Architecture documentation |

## Status

The Hub includes project-scoped GitHub integrations, durable builds, container deployments, preview environments, database provisioning, and an optional AWS EC2 virtual-machine provider. Docker and EC2 adapters are configurable independently; EC2 is disabled by default. Resource operations, builds, and managed deployments expose bounded server-sent status streams; GitHub workflow runs remain available through scoped status and log queries. Unit and mocked-adapter tests pass, but remote Docker, registry, ingress, and AWS behavior have not been verified against live infrastructure. The existing EC2-host Terraform is a transitional single-host configuration, not the target AWS-native runtime architecture.

[Architecture documentation](docs/README.md) · [Platform deployment guide](deployment/README.md)
