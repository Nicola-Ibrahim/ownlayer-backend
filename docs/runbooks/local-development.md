# Local development

## Prerequisites and start

Install Python 3.12+, `uv`, Docker Engine/Desktop, Docker Compose v5.8.1, and Doppler CLI. Use the
`developers-hub` project and `dev` host config.

```sh
uv sync --frozen
doppler login
doppler setup --project developers-hub --config dev
scripts/dev.sh up
scripts/dev.sh status
curl -fsS http://127.0.0.1:8000/health/ready
```

The start command builds/starts the local Compose stack and waits for its one-shot migration
service. It disables Compose `.env` loading and Doppler fallback files. The app reads process
environment only.

## Doppler roles

Create each runtime config and add only settings needed by its Pydantic settings model. Create one
read-only, config-scoped Service Token per role. Put token values in `developers-hub/dev` under the
names below; Compose passes each token only to its matching process. Never put a CLI/personal token
in a container or commit a token.

| Runtime config | Process | Host `dev` token name | Settings source |
| --- | --- | --- | --- |
| `dev_database` | Migration | `DOPPLER_DATABASE_SERVICE_TOKEN` | [`DatabaseSettings`](../../src/shared/db/settings.py) |
| `dev_api` | API | `DOPPLER_API_SERVICE_TOKEN` | [`APISettings`](../../src/api/settings/config.py), [`BackendSettings`](../../src/backend_settings.py), database settings |
| `dev_worker` | Application worker and local-Docker worker | `DOPPLER_APPLICATION_WORKER_SERVICE_TOKEN` | [`WorkerBackendSettings` and `TaskiqSettings`](../../src/worker/settings.py), database settings |
| `dev_relay` | Outbox relay | `DOPPLER_RELAY_SERVICE_TOKEN` | `TaskiqSettings` and database settings |
| `dev_scheduler` | Application scheduler | `DOPPLER_SCHEDULER_SERVICE_TOKEN` | `TaskiqSettings` |
| `dev_provisioning_worker` | Optional provisioning worker | `DOPPLER_PROVISIONING_WORKER_SERVICE_TOKEN` | `InfrastructureWorkerSettings`, `TaskiqSettings`, database settings |
| `dev_provisioning_scheduler` | Optional provisioning scheduler | `DOPPLER_PROVISIONING_SCHEDULER_SERVICE_TOKEN` | `TaskiqSettings` |

Relay and scheduler configs must not contain provider credentials. The normal start checks the
five default token names; `--infrastructure` also requires the two provisioning tokens. Runtime
settings fail at process start if required values are absent. Optional providers remain disabled
without their settings.

## Optional execution profiles

```sh
scripts/dev.sh up --local-docker
scripts/dev.sh up --infrastructure
scripts/dev.sh down
```

`--local-docker` requires `BACKEND_LOCAL_PROVIDER_ENABLED=true`; it mounts the host Docker socket
only into the isolated local worker and scales the default worker to zero. Docker access is
host-level privilege. `--infrastructure` starts the separately configured provisioning worker and
scheduler; server and Terraform execution must also be enabled in the provisioning role config.
Terraform execution remains disabled unless explicitly enabled and has no live-AWS verification.

## Migrations and health

Compose runs `migrate` before dependent processes. For an explicit upgrade use
`scripts/db.sh upgrade --yes`. Useful local health endpoints:

```sh
curl -fsS http://127.0.0.1:8000/health/live
curl -fsS http://127.0.0.1:8000/health/ready
curl -fsS http://127.0.0.1:8000/health/authorization
```

Use `scripts/db.sh psql` for a database shell. `scripts/dev.sh down` preserves PostgreSQL and Redis
volumes.

## Local GitHub App

For source-control integration, register an Ownlayer GitHub App. Use frontend origin
`http://localhost:3000` and callback
`http://localhost:8000/api/v1/source-control/github/complete`. Enable user authorization token
expiration and PKCE. Give only the repository permissions required by enabled features. Configure
the App ID/private key in API and Worker role configs; OAuth client ID/secret and callback belong
only to the API. Local HTTP and insecure cookies are for local/test only; production origins and
callbacks require HTTPS and secure cookies. Webhook features additionally require the webhook secret.

Keep the browser session active through the redirect. Authorization state is single-use, expires,
and is bound to the project, user, and session. GitHub's permissions remain authoritative when
discovering or connecting repositories.

## Common startup failures

| Symptom | Check |
| --- | --- |
| Missing role-scoped Service Token | Add the named read-only token to host `developers-hub/dev`; verify it belongs to the matching runtime config. |
| Settings validation fails inside a container | Check that container's runtime config against the linked Pydantic settings; do not add placeholders or relax validation. |
| Docker daemon unavailable / permission denied | Start local Docker and verify the selected context is a local Unix socket. |
| Container name already used | Run `scripts/dev.sh status`; stop with `scripts/dev.sh down` before starting again. Preserve named data volumes. |
| Provider is disabled or lacks credentials | Confirm the intended optional feature is explicitly enabled and its role config is complete; do not enable it just to silence validation. |

Sources: [developer CLI](../../scripts/dev.sh) · [Compose](../../compose.yaml) · [Doppler entrypoint](../../scripts/docker/doppler-entrypoint.sh)
