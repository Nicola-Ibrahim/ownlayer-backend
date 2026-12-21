# Repository Instructions

## Stack

- Python 3.12+, FastAPI, Pydantic, uv
- PostgreSQL, SQLAlchemy 2, Alembic
- Dishka, Mediator, OPA
- Redis, Taskiq
- Docker, Docker Compose v5.8.1, Doppler
- pytest, Ruff, mypy
- GitHub Actions, GHCR, Terraform

## Architecture Invariants

- Enforce modular monolith, DDD, Clean Architecture and CQRS.
- Preserve Identity and Hub bounded context boundaries.
- Structure domain packages around aggregates, not object categories.
- Keep domain logic independent of frameworks and infrastructure.
- Use `API → Facade → Mediator → Handler → Domain/Repository`.
- Use Facades as bounded context entry points.
- Use Modules for Dishka dependency and handler registration.
- Enforce authorization through OPA at the Facade boundary.
- Separate command and query handlers.
- Own transactions at the Facade/UoW boundary using ACTION-scoped sessions.
- Keep handlers and repositories free of transaction ownership.
- Enforce business invariants within domain models.
- Use repositories for persistence and queries, not business logic.
- Use transactional outbox and Taskiq for durable asynchronous operations.
- Execute infrastructure provisioning through workers and provider adapters.
- Prefer existing components over new abstractions.

## Commands

**Development**

- Dependencies: `uv sync --frozen`
- Authentication: `doppler login`
- Configuration: `doppler setup --config dev`
- Start: `scripts/dev.sh up` (or use the explicit Doppler command documented in `README.md`)
- Stop: `scripts/dev.sh down`
- Database shell: `scripts/db.sh psql`
- Migrations: `scripts/db.sh upgrade --yes`

**Quality**

- Lint: `uv run ruff check src migrations tests`
- Format check: `uv run ruff format --check src migrations tests`
- Types: `uv run mypy src`
- Unit tests: `uv run pytest -q tests/unit`
- Run affected integration and acceptance tests when applicable.

## Configuration & Delivery

- Docker for shipping; Docker Compose for local orchestration.
- Keep `compose.yaml` as the single source for local development and integration testing; do not use it as AWS deployment configuration.
- Preserve local build targets; use immutable image digests and `--no-build` for OCI consumers.
- Route developer Compose and database operations through authenticated Doppler workflows.
- Use Pydantic settings and runtime environment variables exclusively.
- Compose forwards application settings without defaults.
- Optional integrations default to `None` and remain disabled without credentials.
- Keep `.env` complete for Doppler upload, ignored and never loaded by the application.
- No custom configuration loaders, environment generators or secret mounts.
- PostgreSQL owns initialization settings; applications receive `DATABASE_URL` at runtime.
- Never commit secrets or resolve confidential values into release artifacts.
- Validate candidate runtime image digests independently; promote the identical verified images.
- Keep the Compose version aligned across documentation, CI and release validation.

## Agent Workflow

- Inspect relevant implementation before editing.
- Reuse existing conventions and components.
- Keep changes focused, typed, secure and testable.
- Avoid redundant files, dependencies and abstractions.
- Execute directly by default; delegate only independent tasks with clear benefits.
- No nested delegation or duplicated investigation.
- Activate only necessary skills; read only relevant documentation.
- Run affected tests and quality checks.
- Review regressions, security and architectural compliance.
- Report changes, validation results and unresolved issues concisely.
