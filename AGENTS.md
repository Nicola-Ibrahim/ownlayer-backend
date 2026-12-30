# Repository Instructions

## Stack

- Python 3.14+, FastAPI, Pydantic, uv
- PostgreSQL, SQLAlchemy 2, Alembic
- Dishka, Mediator, OPA
- RabbitMQ, Taskiq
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
- Organize FastAPI endpoints by capability: keep handlers in `routes.py`, HTTP models in `schemas.py`, and use `router.py` only for meaningful composition.
- Use Modules for Dishka dependency and handler registration.
- Enforce authorization through OPA at the Facade boundary.
- Separate command and query handlers.
- Own transactions at the Facade/UoW boundary using ACTION-scoped sessions.
- Keep handlers and repositories free of transaction ownership.
- Identity handlers execute within Facade-managed atomic transactions and receive repositories and application ports through constructor injection.
- Identity handlers expose `execute()` and orchestrate one business use case; they do not open, commit or resolve transactions.
- Local password hashing and verification use `asyncio.to_thread()` and do not require a separate transaction framework.
- Facades coordinate authorization, execution and `Result` mapping; Modules contain dependency and handler registration only.
- Do not hold database transactions open during unpredictable external network operations; run long-running infrastructure work through workers.
- Permit explicitly bounded interactive provider reads or verifications inside the normal Facade UnitOfWork when needed to preserve one atomic application operation. Require strict provider and total request timeouts, no long retries or backoff, no infrastructure provisioning or lengthy external mutations, and no unnecessary database locks. Preserve explicit transaction boundaries when an operation cannot be safely bounded or needs durable intermediate progress.
- Avoid premature optimization and unnecessary execution abstractions.
- Enforce business invariants within domain models.
- Use repositories for persistence and queries, not business logic.
- Use transactional outbox and Taskiq for durable asynchronous operations.
- Execute infrastructure provisioning through workers and provider adapters.
- Prefer existing components over new abstractions.

## Shared Packages and Messaging

- Keep `shared` limited to justified technical infrastructure and stable cross-runtime persisted formats. Keep business contracts with their owning bounded context.
- Hub owns public execution message names and payloads. Worker consumes them and registers Taskiq tasks; producers atomically write domain state and outbox messages, while the relay publishes and schedulers enqueue due work.
- Keep stable message names and payload compatibility through the documented migration window. Do not retain Python import aliases as a substitute for wire compatibility.
- Permit API and Worker to share database technical infrastructure and explicit Hub message contracts; shared code must not import component implementations.
- Insert outbox rows in the same database transaction as the business state change. Keep relay and scheduler lifecycle in their owning runtime.

## Commands

**Development**

- Dependencies: `uv sync --frozen --all-extras`
- Authentication: `doppler login`
- Configuration: `doppler setup --config dev`
- Start: `scripts/dev.sh up` (or use the explicit Doppler command documented in `README.md`)
- Stop: `scripts/dev.sh down`
- Database shell: `scripts/db.sh psql`
- Migrations: `scripts/db.sh upgrade --yes`

**Quality**

- Lint: `uv run --all-extras ruff check src migrations tests`
- Format check: `uv run --all-extras ruff format --check src migrations tests`
- Types: `uv run --all-extras mypy src`
- Unit tests: `uv run --all-extras pytest -q tests/unit`
- Run affected integration and acceptance tests when applicable.

## Configuration & Delivery

- Use component-owned `src/api/Dockerfile`, `src/worker/Dockerfile`, and `policies/Dockerfile`.
- Publish independent API, Worker, and OPA images; all background roles share one Worker image.
- Run Worker, outbox relay, and schedulers as independent processes with role-scoped settings and queue permissions.
- Keep `compose.yaml` for local development and integration testing only; never use it as AWS deployment configuration.
- Use Doppler on the development host with Container Env Vars integration. Keep `dev`, `stg`, and `prd` in the configured project; local Compose uses `dev`.
- Forward required settings explicitly through reusable Compose mappings, with each service receiving only what it needs. Keep defaults and validation in Pydantic.
- Never install Doppler in application images or pass secrets during image builds. Build environment-independent images and inject runtime configuration separately in CI and production.
- Do not use `.env`, `env_file`, generated environment files, or secret mounts. Never pass Doppler authentication credentials into containers.
- Keep optional integrations disabled without credentials and fail startup when enabled features lack required settings.
- Keep host Docker-socket access out of default services; enable it only for the explicit isolated local provisioning profile.
- Keep Ownlayer deployment configuration under `deployment/` and customer Terraform/Ansible templates under `src/worker/templates/`.
- Never commit secrets or resolve confidential values into image layers or release artifacts.
- Validate candidate image digests independently and promote the identical verified API, Worker, and OPA images.
- Keep the Compose version aligned across documentation, CI, and release validation.

## Agent Workflow

- Inspect relevant implementation before editing.
- Reuse existing conventions and components.
- Keep changes focused, typed, secure and testable.
- Use Python 3.14 syntax, including PEP 695 type parameters and built-in collection types.
- Use `TYPE_CHECKING` only for imports needed by annotations when runtime imports would add a
  dependency or create a cycle. Python 3.14 already defers annotations, so omit quoted forward
  references and `from __future__ import annotations`.
- Avoid redundant files, dependencies and abstractions.
- Execute directly by default; delegate only independent tasks with clear benefits.
- No nested delegation or duplicated investigation.
- Activate only necessary skills; read only relevant documentation.
- Run affected tests and quality checks.
- Review regressions, security and architectural compliance.
- Report changes, validation results and unresolved issues concisely.

## Documentation

- Prefer Mermaid diagrams for architecture and system flows.
- Keep documentation concise and implementation-focused.
- Document decisions and invariants, not generic concepts.
- Do not duplicate source code, settings or API contracts.
- Do not store implementation prompts or agent reports in docs.
- Update existing documents instead of creating redundant files.
- Keep operational runbooks separate from architecture documentation.
- Clearly distinguish implemented and proposed architecture.
- Remove obsolete documentation after preserving valid requirements.

## Testing

- Test business behavior, invariants and public contracts.
- Avoid coupling tests to internal implementation details.
- Preserve behavioral guarantees during refactoring.
- Update tests when requirements or contracts intentionally change.
- Remove obsolete tests and redundant coverage.
- Never weaken assertions merely to make failing tests pass.
- Do not preserve obsolete production code solely to satisfy outdated tests.
