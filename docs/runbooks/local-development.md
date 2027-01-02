# Local development

## Prerequisites and start

Install Python 3.14+, `uv`, Docker Engine/Desktop, Docker Compose v5.8.1, and Doppler CLI. Use the
`developers-hub` project and `dev` host config.

```sh
uv sync --frozen --all-packages --group dev
doppler login
doppler setup --project developers-hub --config dev
scripts/dev.sh start
scripts/dev.sh status
curl -fsS http://127.0.0.1:8000/health/ready
```

The start command builds/starts the local Compose stack and waits for its one-shot migration
service. It disables Compose `.env` loading and Doppler fallback files. The app reads process
environment only.

## RabbitMQ containers

Compose runs one broker: `rabbitmq`. `rabbitmq-permissions` is a one-shot initializer that waits for
the broker, applies Taskiq users and permissions, then exits. The `worker`, schedulers, relay, and
Backend result consumer are application processes connected to that broker, not additional brokers.

## Doppler configuration

Use the single `developers-hub/dev` config for local development. `scripts/dev.sh start` runs Compose
under the authenticated host Doppler CLI and maps only the settings each process needs. No
Doppler token, CLI credential, fallback file, or `.env` file is passed into a container. Relay and
scheduler receive database/queue settings only; provider credentials go only to API and worker
processes that use them. Runtime settings fail at process start if required values are absent.
Optional providers remain disabled without their settings.

## Start configured services

Use the same command for the ordinary stack and enabled provider services:

```sh
scripts/dev.sh start
scripts/dev.sh down
```

Compose owns service selection and dependencies. Set Doppler's `COMPOSE_PROFILES` to
`infrastructure`, `local-docker`, or `infrastructure,local-docker` when those profiles are needed.
The provider feature flags still control provider behavior inside the selected services.
`local-docker` is the only profile that mounts the host Docker socket.
Terraform execution remains disabled unless explicitly enabled and has no live-AWS verification.

Backend and Worker use one logical PostgreSQL database for business state, execution state and the
transactional outbox. Add these values to Doppler `dev`:

- `DATABASE_URL`, `WORKER_RUNTIME_DATABASE_URL`, `OUTBOX_RELAY_DATABASE_URL`, and
  `DATABASE_MIGRATION_URL` must target the same PostgreSQL database and use separate Backend,
  Worker, outbox relay, and migration roles.
- `BACKEND_RUNTIME_DATABASE_ROLE`, `WORKER_RUNTIME_DATABASE_ROLE`, and
  `OUTBOX_RELAY_DATABASE_ROLE` must match the runtime usernames in those URLs.
- `BACKEND_RUNTIME_DATABASE_PASSWORD`, `WORKER_RUNTIME_DATABASE_PASSWORD`,
  `OUTBOX_RELAY_DATABASE_PASSWORD`, and `DATABASE_MIGRATION_PASSWORD` provision those roles.
- `WORKER_DATABASE_CUTOVER_MODE=copy` when migrating an existing Worker database. Set
  `WORKER_DATABASE_CUTOVER_URL` to its migration DSN and `WORKER_DATABASE_CUTOVER_QUIESCED=true`
  after stopping Worker writers. Use `WORKER_DATABASE_CUTOVER_MODE=empty` only after verifying
  there is no Worker database state to preserve. Copy mode leaves identical destination records
  unchanged and fails on conflicting records so it cannot overwrite execution state.
- `WORKER_SERVER_VERIFICATION_ENABLED=true`

The URLs must target the Compose `postgres` service. Compose starts the `database-access` one-shot
service after PostgreSQL is healthy. It synchronizes runtime and migration role passwords and
grants from Doppler before allowing migrations to start. Password updates take effect without
recreating the database volume. Keep
`WORKER_DATABASE_CUTOVER_MODE=empty` only after confirming this local database has no Worker state;
choose `copy` for an existing Worker database.

Start the application stack with the single entry point:

```sh
scripts/dev.sh start
```

The migration service uses the migration DSN. Worker runtime uses the Worker DSN; the unified
outbox relay uses its dedicated role, which can read and update outbox publication state but cannot
write message contents. The `outbox-relay` and `backend-result-consumer` run with the ordinary
application stack. Worker reads the limited execution context it needs from the same database and
publishes business transitions through the transactional outbox for Backend application handlers.

## Migrations and health

Compose runs the single Backend Alembic migration runner before Backend and Worker processes.
It applies grants so Backend can access business tables, Worker can access execution tables,
and both can use the transactional outbox. Worker runtime connections use their own role against
the same logical database.
Worker runtime and the unified outbox relay use their role-scoped runtime DSNs. For an explicit Backend upgrade
use `scripts/db.sh upgrade --yes`. Useful local health endpoints:

```sh
curl -fsS http://127.0.0.1:8000/health/live
curl -fsS http://127.0.0.1:8000/health/ready
curl -fsS http://127.0.0.1:8000/health/authorization
```

Use `scripts/db.sh psql` for a database shell. `scripts/dev.sh down` preserves PostgreSQL and
RabbitMQ volumes.

## Redis cutover

Compose now starts RabbitMQ and does not remove older Docker volumes. Before changing an existing
runtime, stop Redis publishers and consumers, inspect stream entries and delayed tasks, and drain or
explicitly account for every outstanding message and operation. The cutover does not copy Redis
messages into RabbitMQ. Keep the existing `task_queue_data` volume until the drain is verified; do
not run `docker compose down --volumes` as part of this migration.

## Local GitHub App

For source-control integration, register an Ownlayer GitHub App. Use frontend origin
`http://localhost:3000` and callback
`http://localhost:8000/api/v1/source-control/github/complete`. Enable user authorization token
expiration and PKCE. Give only the repository permissions required by enabled features. Configure
the App settings in the host `dev` config; Compose passes them to API and Worker, and never to Relay,
Scheduler, or the database migration process. Local HTTP and insecure cookies are for local/test only; production origins and
callbacks require HTTPS and secure cookies. Webhook features additionally require the webhook secret.

Keep the browser session active through the redirect. Authorization state is single-use, expires,
and is bound to the project, user, and session. GitHub's permissions remain authoritative when
discovering or connecting repositories.

## Common startup failures

| Symptom | Check |
| --- | --- |
| Doppler cannot read config | Run `doppler login`, then confirm `doppler setup --project developers-hub --config dev` in the repository. |
| Settings validation fails inside a container | Check the process’s Compose environment map against its Pydantic settings; do not add placeholders or relax validation. |
| Docker daemon unavailable / permission denied | Start local Docker and verify the selected context is a local Unix socket. |
| Container name already used | Run `scripts/dev.sh status`; stop with `scripts/dev.sh down` before starting again. Preserve named data volumes. |
| Provider is disabled or lacks credentials | Confirm the intended optional feature is explicitly enabled and its settings exist in the host `dev` config; do not enable it just to silence validation. |

Sources: [developer CLI](../../scripts/dev.sh) · [Compose](../../compose.yaml) · [settings](../../backend/src/backend_settings.py)
