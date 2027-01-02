# Ownlayer

Ownlayer helps developers deploy applications on infrastructure they own and control. It provides
project and repository management, reviewed hosting configuration, customer infrastructure
operations, and delivery status without making Ownlayer the application host.

**Your code. Your infrastructure. Your control.**

## Architecture

```mermaid
flowchart TB
    Developer["Developer"] --> Frontend["External frontend"]
    Frontend --> API["Ownlayer API: Identity and Hub"]
    API --> DB[("PostgreSQL")]
    API --> OPA["OPA"]
    DB --> Relay["Unified outbox relay"] --> RabbitMQ[("RabbitMQ command and result exchanges")]
    RabbitMQ --> General["Application queue / worker"]
    RabbitMQ --> Infra["Infrastructure queue / worker"]
    RabbitMQ --> Results["Backend result queue"] --> ResultConsumer["Backend result consumer"] --> DB
    API --> GitHub
    General --> GitHub["GitHub"]
    Infra --> Customer["Customer VPS / AWS"]
```

## Main capabilities

- Invitation-only accounts, organizations, projects, and project membership.
- GitHub App repository connections, source review, and customer-owned GitHub Actions delivery.
- Versioned FastAPI/PostgreSQL hosting configuration for customer VPS deployments.
- Durable resource and infrastructure operations, including optional provider integrations.

The system has a Python modular monolith with Identity and Hub bounded contexts. API, OPA,
PostgreSQL, RabbitMQ, worker roles, relays, and schedulers run as separate processes or containers.
See the [system overview](docs/architecture/system-overview.md).

## Technology

Python 3.14 · FastAPI · Pydantic · SQLAlchemy · PostgreSQL · Dishka · Mediator · OPA · RabbitMQ ·
TaskIQ · Docker · Terraform · GitHub Actions

## Quick start

Requires Docker Engine/Desktop, Docker Compose v5.8.1, Bash, Python, and Doppler CLI access to the
`developers-hub/dev` config.

```sh
uv sync --frozen --all-packages --group dev
doppler login
doppler setup --project developers-hub --config dev
scripts/dev.sh start
```

The host `developers-hub/dev` config supplies local Compose settings; no Doppler token is passed
into a container. Set `COMPOSE_PROFILES` in Doppler to select the optional Compose profiles.
The [local-development runbook](docs/runbooks/local-development.md) covers settings, local Docker
provisioning, migrations, and startup failures.

| Command | Purpose |
| --- | --- |
| `scripts/dev.sh status` | Inspect local services |
| `scripts/dev.sh down` | Stop services and preserve PostgreSQL and RabbitMQ volumes |
| `scripts/db.sh psql` | Open the local PostgreSQL shell |
| `scripts/db.sh upgrade --yes` | Apply database migrations |

## API and documentation

- Local OpenAPI UI: <http://127.0.0.1:8000/docs>
- Authoritative contract: [`tests/contracts/openapi.json`](tests/contracts/openapi.json)
- [Documentation index](docs/README.md)
- [Product](docs/product.md)
- [Architecture](docs/architecture/system-overview.md)
- [Deployment](docs/infrastructure/deployment.md)
- [Verification runbook](docs/runbooks/verification.md)

## Development checks

```sh
uv run ruff check backend worker packages tests
uv run ruff format --check backend worker packages tests
uv run mypy
uv run pytest -q tests/unit
```

See [CI/CD](docs/infrastructure/ci-cd.md) for the full CI and release gates.
