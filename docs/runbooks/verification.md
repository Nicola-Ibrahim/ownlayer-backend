# Verification

## Local stack

```sh
scripts/dev.sh up
scripts/dev.sh status
curl -fsS http://127.0.0.1:8000/health/live
curl -fsS http://127.0.0.1:8000/health/ready
curl -fsS http://127.0.0.1:8000/health/authorization
```

Check `migrate` completed successfully before diagnosing API/worker startup. Inspect process logs
with `scripts/dev.sh logs SERVICE` for `api`, `migrate`, `opa`, `command-relay`, `worker`, or
`scheduler`.

| Area | Evidence |
| --- | --- |
| Outbox | Relay is healthy; accepted operations move from pending to published and their worker-visible status changes. Relay publication is at-least-once. |
| TaskIQ | Worker role is healthy and consumes its configured queue; provisioning work stays on its separate role/queue. |
| SSE | A signed-in, authorized UI opens the operation events URL and receives status snapshots; refresh the status endpoint after reconnect. |
| GitHub | App callback completes in the same browser session; available repositories and workflow/deployment reads match connector permissions. |

Do not use a task message as evidence of completion. Confirm the persisted operation/build/deployment
state. SSE is a current-state stream and may skip intermediate snapshots.

## Independent server verification

New requests are written with the Backend verification operation and `server.verify.v2` command in
one Backend transaction. The provisioning Worker persists claims, leases, attempts, retries and
provider observations only in its separate database. It obtains a short lived context from the
private authenticated API, performs the bounded SSH check, and writes its result to a Worker outbox
in the same transaction as the execution outcome. The result relay publishes to the dedicated
RabbitMQ result queue. The Backend consumer applies accepted progress or terminal outcomes through
`HubFacade` in one Backend transaction and acknowledges only after that succeeds.

Backend owns server identity/version, encrypted credentials, operation identity and visible status.
Worker owns attempts, claim tokens and expiry, retry timing, deadline recovery and technical
outcomes. The Worker does not access Backend server or verification tables. Backend and Worker
migrations must both be applied; the private context API, service token, Worker database grants,
command relay, result relay and Backend result consumer must be healthy.

Historical v1 migrations and persisted messages are retained. This runtime uses the independent v2
command and result contracts; do not delete, rewrite or replay historical messages as part of this
runbook. Inspect the Worker execution rows and both outboxes together with the RabbitMQ queues when
investigating an incomplete operation.

### Result exchange cutover

The new result exchange changes the durable delay queue's dead-letter exchange and removes the
result queue's legacy binding to the command exchange. Drain the existing queues before deploying
that topology:

1. Stop `server-verification-result-relay`. Leave the old Backend result consumer running so it
   can drain published and delayed results.
2. Inspect `server-verification-results` and `server-verification-results.delay` with
   `rabbitmqctl list_queues -p / name messages_ready messages_unacknowledged`. Wait until both
   `messages_ready` and `messages_unacknowledged` are zero for both queues. If messages remain,
   keep the old topology and consumer in place until they drain.
3. Stop `backend-result-consumer` and delete the two now-empty queues:

   ```sh
   rabbitmqctl delete_queue -p / server-verification-results
   rabbitmqctl delete_queue -p / server-verification-results.delay
   ```

4. Deploy and start the result relay and consumer. They recreate the queues on the result exchange.
   Keep `ownlayer.tasks.dead-letter`; it is shared and may hold command dead letters.

Worker outbox rows remain durable while the result relay is stopped. Do not delete the result queues
when they contain ready or unacknowledged messages. Substitute the configured result queue name if
it differs from `server-verification-results`.

## Non-production customer hosting acceptance

Use a dedicated staging Ownlayer instance and disposable customer resources only. Do not use
production data, credentials, repositories, domains, or servers.

**Prerequisites:**

- Separate private GitHub repository with Actions, GHCR access, and only required GitHub App permissions.
- Two disposable supported Debian/Ubuntu VPS instances and separate development/production DNS.
- Trusted host-key fingerprints obtained independently from the provider console.
- Two GitHub users: deployment initiator and a different production reviewer.
- Disposable application settings and databases supplied only through staging secrets and customer
  server environment files.

**Acceptance path:**

1. Create a test organization/project, connect GitHub and a repository, register a service and
   persistent development/production environments.
2. Register and verify both servers. Request their approved runtime configuration; confirm the
   deployment account uses its isolated rootless Docker daemon.
3. Select the versioned FastAPI/PostgreSQL blueprint and prepare an immutable source revision.
   Review proposed files and confirm no existing customer files are overwritten and no credentials
   are generated.
4. Review the configuration pull request. Confirm approval applies to its current head, merge it,
   then accept it in Ownlayer. Stale or unapproved heads must be rejected.
5. Configure distinct customer-owned environment files and database credentials on the two servers.
   Verify backup/restore assets and review their local storage/retention limitations.
6. Request a build. Confirm the persisted success matches source SHA, accepted configuration,
   workflow run, and immutable image digest; a successful dispatch request alone is insufficient.
7. Deploy to development and verify the same digest, pinned SSH host key, HTTPS health, and database
   connectivity.
8. Promote that exact digest to production. Verify GitHub environment protection and a separate
   reviewer. Production becomes active only after workflow completion and health verification.
9. Reload the UI and verify onboarding, operations, build, deployment, and active release state.
   Retry/recovery must not create duplicate external resources.

Stop if GitHub cannot persist required reviewers and prevention of self-review. Ownlayer must fail
before uploading deployment credentials; do not remove protections to continue.

## Evidence and cleanup

Record only non-secret evidence: image digests, resource/operation IDs, workflow URLs, source and
configuration SHAs, environment protection readback, health outcomes, and sanitized failures. Never
capture tokens, private keys, cookies, authorization headers, environment files, or database URLs.

Disconnect delivery and server management to remove Hub-managed credential copies. Verify customer
GitHub secrets and authorized SSH keys have been replaced or removed before revoking access. Delete
test resources only after confirming ownership and retaining necessary evidence. This runbook does
not automate or authorize destructive cleanup.

## Test commands

```sh
uv run --frozen --all-extras pytest -q tests/unit
uv run --frozen --all-extras pytest -q
uv run --frozen --all-extras pytest -q tests/acceptance
```

The full suite needs the integration dependencies configured by CI. Packaged acceptance needs
Docker and the candidate API, Worker, and OPA images. See [CI/CD](../infrastructure/ci-cd.md).

Sources: [acceptance tests](../../tests/acceptance/) · [CI workflow](../../.github/workflows/ci.yml) · [release acceptance](../../.github/workflows/release.yml)
