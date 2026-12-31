# Local development

## Prerequisites and start

Install Python 3.14+, `uv`, Docker Engine/Desktop, Docker Compose v5.8.1, and Doppler CLI. Use the
`developers-hub` project and `dev` host config.

```sh
uv sync --frozen --all-packages --group dev
doppler login
doppler setup --project developers-hub --config dev
scripts/dev.sh up
scripts/dev.sh status
curl -fsS http://127.0.0.1:8000/health/ready
```

The start command builds/starts the local Compose stack and waits for its one-shot migration
service. It disables Compose `.env` loading and Doppler fallback files. The app reads process
environment only.

## Doppler configuration

Use the single `developers-hub/dev` config for local development. `scripts/dev.sh up` runs Compose
under the authenticated host Doppler CLI and maps only the settings each process needs. No
Doppler token, CLI credential, fallback file, or `.env` file is passed into a container. Relay and
scheduler receive database/queue settings only; provider credentials go only to API and worker
processes that use them. Runtime settings fail at process start if required values are absent.
Optional providers remain disabled without their settings.

## Optional execution profiles

```sh
scripts/dev.sh up --local-docker
scripts/dev.sh up --infrastructure
scripts/dev.sh down
```

`--local-docker` requires `BACKEND_LOCAL_PROVIDER_ENABLED=true`; it mounts the host Docker socket
only into the isolated local worker and scales the default worker to zero. Docker access is
host-level privilege. `--infrastructure` starts the provisioning worker and scheduler; server and
Terraform execution must also be enabled in the host `dev` config. The ordinary application worker
does not receive provisioning credentials or controls; Pydantic keeps those execution flags off by
default.
Terraform execution remains disabled unless explicitly enabled and has no live-AWS verification.

The Worker uses a separate logical database on the existing local PostgreSQL instance for all
execution state and its outbox. Provision it without changing the existing volume, then add these
values to Doppler `dev`:

- `WORKER_DATABASE_NAME`, `WORKER_DATABASE_USER`, `WORKER_DATABASE_PASSWORD`
- `WORKER_MIGRATION_USER`, `WORKER_MIGRATION_PASSWORD`
- `WORKER_DATABASE_URL` for runtime access and `WORKER_MIGRATION_DATABASE_URL` for Alembic
- `WORKER_SERVER_VERIFICATION_ENABLED=true`
- `WORKER_SERVER_VERIFICATION_BACKEND_CONTEXT_URL=http://internal-execution-api:8081`
- `BACKEND_WORKER_EXECUTION_TOKEN` (a dedicated random service token)

Run the idempotent role/database setup through the host Doppler environment before the profile:

```sh
scripts/db/provision-worker-database.sh
scripts/dev.sh up --infrastructure
```

The Worker migration service uses the migration DSN. Worker runtime and result relay use the
restricted runtime DSN. The private execution API has no published host port and is reachable from
the infrastructure Worker only on Compose's internal execution network. Production must use HTTPS
for the context URL.

## Migrations and health

Compose runs `migrate` before dependent processes. With the infrastructure profile it also runs
Compose runs `worker-migrate` against the separate Worker database before any Worker process.
Worker runtime and result relay use the restricted runtime DSN. For an explicit Backend upgrade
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
