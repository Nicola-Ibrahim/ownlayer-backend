# Local Doppler runtime configuration

## Configuration model

Local Compose uses the `developers-hub` project with the existing `dev` config on the host. The
host CLI login is used only by `scripts/dev.sh` for Compose interpolation and preflight checks.
Containers do not receive that developer token. The host `dev` config must contain a separate
read-only Doppler Service Token for each runtime config below. Compose passes one token to one
container role, and the container entrypoint runs `doppler run --no-fallback` against the
Service Token's own config scope. It removes the token from the environment before launching the
application command.

| Compose service | Runtime config | Service Token setting in host `dev` config |
| --- | --- | --- |
| `migrate` | `dev_database` | `DOPPLER_DATABASE_SERVICE_TOKEN` |
| `api` | `dev_api` | `DOPPLER_API_SERVICE_TOKEN` |
| `worker`, `local-docker-worker` | `dev_worker` | `DOPPLER_APPLICATION_WORKER_SERVICE_TOKEN` |
| `outbox-relay` | `dev_relay` | `DOPPLER_RELAY_SERVICE_TOKEN` |
| `scheduler` | `dev_scheduler` | `DOPPLER_SCHEDULER_SERVICE_TOKEN` |
| `provisioning-worker` | `dev_provisioning_worker` | `DOPPLER_PROVISIONING_WORKER_SERVICE_TOKEN` |
| `provisioning-scheduler` | `dev_provisioning_scheduler` | `DOPPLER_PROVISIONING_SCHEDULER_SERVICE_TOKEN` |

`local-docker-worker` shares the application worker token because it runs the same application
worker role; Compose separately grants it access to the local Docker socket. The infrastructure
profile is opt-in and does not enable customer providers by itself.

## Settings ownership

Create each runtime config in the Doppler dashboard and put only settings needed by that role in
it. Do not copy the full `dev` config into every runtime config. Each process's Pydantic settings
model remains the source of required setting names and validation. The exact settings types are
`src/backend_settings.py:BackendSettings`,
`src/worker/settings.py:WorkerBackendSettings`,
`src/worker/settings.py:InfrastructureWorkerSettings`,
`src/worker/settings.py:TaskiqSettings`, and
`src/shared/db/settings.py:DatabaseSettings`.

- `dev_database`: all `DATABASE_*` settings required by `DatabaseSettings`.
- `dev_api`: all `API_*` and `DATABASE_*` settings, plus the required `BACKEND_*` values in
  `BackendSettings`: `BACKEND_ENVIRONMENT`, `BACKEND_TOKEN_PEPPER`, `BACKEND_RESOURCE_KEY_ID`,
  `BACKEND_DOCKER_URL`, `BACKEND_POSTGRES_IMAGE`, `BACKEND_POSTGRES_VERSION`,
  `BACKEND_ADVERTISED_HOST`, `BACKEND_LOCAL_PROVIDER_ENABLED`, all four
  `BACKEND_LOCAL_TARGET_MAX_*` capacities, `BACKEND_OPA_URL`, and `BACKEND_GITHUB_API_URL`. Include
  `BACKEND_GITHUB_APP_*`, `BACKEND_GITHUB_CLIENT_*`, `BACKEND_GITHUB_CALLBACK_URL`,
  `BACKEND_GITHUB_WEBHOOK_SECRET`, `BACKEND_INSTALLATION_ID`, `BACKEND_RESOURCE_KEY`, and enabled
  `BACKEND_RDS_*` or `BACKEND_EC2_VM_*` settings needed by API-facing features. Keep the API's
  `BACKEND_DOCKER_URL` on a non-secret local Unix-socket value when its worker needs remote Docker
  credentials. Do not send Docker TLS private-key material to the API. If customer-server execution
  is enabled, include
  `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY` and `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID` so the
  API can encrypt persisted server credentials. `BACKEND_AWS_CONNECTION_ACCESS_KEY_ID`,
  `BACKEND_AWS_CONNECTION_SECRET_ACCESS_KEY`, and `BACKEND_AWS_CONNECTION_SESSION_TOKEN` are
  optional API-side credentials for the AWS connection verifier. Do not put `BACKEND_BUILD_*` or
  `BACKEND_DEPLOYMENT_*` endpoint credentials here.
- `dev_worker`: all `DATABASE_*` and `TASKIQ_*` settings required by `DatabaseSettings` and
  `TaskiqSettings`, plus the required backend values in `WorkerBackendSettings` listed for the API
  except API-only `BACKEND_TOKEN_PEPPER`, OAuth `BACKEND_GITHUB_CLIENT_*`, callback, and webhook
  settings. Include `BACKEND_GITHUB_APP_*` and `BACKEND_RESOURCE_KEY` when worker operations use
  them. Put enabled `BACKEND_RDS_*` and `BACKEND_EC2_VM_*` settings here, including
  `BACKEND_RDS_CA_CERTIFICATE_PEM` when RDS provisioning is enabled. `AWS_ACCESS_KEY_ID`,
  `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, `AWS_REGION`, and `AWS_DEFAULT_REGION` belong here
  only when required by the enabled RDS or EC2 provider; prefer the standard AWS credential chain.
  Put `BACKEND_DOCKER_TLS_*`, `BACKEND_BUILD_*`, and `BACKEND_DEPLOYMENT_*` mutual-TLS and registry
  settings here only when those application-worker providers are enabled. Do not put customer-server
  credential encryption keys here.
- `dev_relay`: all `DATABASE_*` and `TASKIQ_*` settings required by `DatabaseSettings` and
  `TaskiqSettings`.
- `dev_scheduler`: all `TASKIQ_*` settings required by `TaskiqSettings`; no database or provider
  credentials.
- `dev_provisioning_worker`: all `DATABASE_*` and `TASKIQ_*` settings, plus
  `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY`, `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID`,
  `BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED`, and `BACKEND_TERRAFORM_EXECUTION_ENABLED` when those
  capabilities are enabled. This worker loads `InfrastructureWorkerSettings`; it does not need the
  API or application-worker provider settings. Terraform uses the customer's persisted AWS
  connection credentials. Do not add GitHub, RDS/EC2 provider, build, deployment, or general AWS
  credentials to this role.
- `dev_provisioning_scheduler`: all `TASKIQ_*` settings required by `TaskiqSettings`; no database
  or provider credentials.

The role configs must include all non-optional settings required by their actual settings model.
Missing settings should fail Pydantic validation at startup. Do not solve validation failures by
adding secrets to a source-code allowlist or by adding defaults for required credentials.

The host `dev` config also supplies Compose-only values: `POSTGRES_DB`, `POSTGRES_USER`,
`POSTGRES_PASSWORD`, optional `POSTGRES_IMAGE` and `REDIS_IMAGE`, optional `API_PORT`, and
`DOCKER_SOCKET_GID` when using the local Docker profile. `API_IMAGE`, `WORKER_IMAGE`, and `OPA_IMAGE`
are optional image overrides. Keep the seven `DOPPLER_*_SERVICE_TOKEN` values in this host config;
they are only passed to the corresponding containers.

## Dashboard setup

1. In Doppler, open the `developers-hub` project and create the runtime configs shown above.
2. Add each role's required settings to its config. Keep optional provider settings absent or
   disabled until that provider is configured and reviewed.
3. For each config, create a read-only Service Token scoped to that single config. Do not use a
   Personal or CLI token as a container token.
4. Add the seven token values to the host `dev` config using the setting names in the table.
   Never paste token values into the repository, shell history, issue tracker, or chat.
5. From this checkout run `doppler setup --project developers-hub --config dev`, then use
   `scripts/dev.sh up`.

Service Tokens are read-only and config-scoped. Rotate or revoke a token in Doppler if it is
exposed. The Compose project name remains `devops-hub`; `scripts/dev.sh down` preserves the named
PostgreSQL and Redis volumes. Do not remove the PostgreSQL container or volume to resolve a Compose
name conflict. Check `scripts/dev.sh status` first; a second concurrent `up` can collide with an
already-running container.

## Current setup status

The repository does not create remote Doppler configs, settings, or tokens. The inspected
`developers-hub/dev` config does not currently contain the seven Service Token setting names, nor
the GitHub App/OAuth setting names required to enable those integrations. An authorized Doppler
project administrator must create the role configs, add the settings, create scoped tokens, and
add the seven token values to host `dev` before restarting Compose with this per-role token flow.
`scripts/dev.sh up` checks the standard API, migration, worker, relay and scheduler tokens before
calling Docker, then reports any missing setting names without printing values. Provisioning-role
tokens are checked only when `--infrastructure` is selected. `status`, `logs`, and `down` remain
available when tokens are missing. Do not put placeholder values in Doppler. CI and deployed
runtimes use direct role-specific environment injection and do not require these local Service
Tokens.

The application does not load `.env` files. The local Compose and database scripts disable
Doppler fallback-file behavior with `--no-fallback`.

References: [Doppler Service Tokens](https://docs.doppler.com/docs/service-tokens) ·
[Doppler Docker Compose](https://docs.doppler.com/docs/docker-compose) ·
[Doppler fallback files](https://docs.doppler.com/docs/automatic-fallbacks)
