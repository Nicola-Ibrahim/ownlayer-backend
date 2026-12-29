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
with `scripts/dev.sh logs SERVICE` for `api`, `migrate`, `opa`, `outbox-relay`, `worker`, or
`scheduler`.

| Area | Evidence |
| --- | --- |
| Outbox | Relay is healthy; accepted operations move from pending to published and their worker-visible status changes. Relay publication is at-least-once. |
| TaskIQ | Worker role is healthy and consumes its configured queue; provisioning work stays on its separate role/queue. |
| SSE | A signed-in, authorized UI opens the operation events URL and receives status snapshots; refresh the status endpoint after reconnect. |
| GitHub | App callback completes in the same browser session; available repositories and workflow/deployment reads match connector permissions. |

Do not use a task message as evidence of completion. Confirm the persisted operation/build/deployment
state. SSE is a current-state stream and may skip intermediate snapshots.

## Server verification v2 ownership and cutover

New requests are written with the Backend verification operation and `server.verify.v2` command in
one Backend transaction. The provisioning Worker persists claims, leases, attempts, retries and
provider observations only in its separate database. It obtains a short lived context from the
private authenticated API, performs the bounded SSH check, and writes its result to a Worker outbox
in the same transaction as the execution outcome. The result relay publishes to the dedicated
results stream. The Backend consumer applies accepted progress or terminal outcomes through
`HubFacade` in one Backend transaction and acknowledges only after that succeeds.

Backend owns server identity/version, encrypted credentials, operation identity and visible status.
Worker owns attempts, claim tokens and expiry, retry timing, deadline recovery and technical
outcomes. The Worker does not access Backend server or verification tables on the v2 path.

The legacy v1 worker path remains for messages and active operations that existed before this
release. Do not remove its key or handler until all of these are true:

1. No Backend verification row is `pending` or `running` from the v1 era.
2. No unpublished Backend outbox row has topic `server.verify.v1`.
3. The infrastructure Redis stream has no queued v1 verification message or pending consumer-group
   entry, and the old worker has drained its in-flight claims.
4. No Worker v2 result outbox row is unpublished and the Backend result consumer has no pending
   result entries.
5. Backend and Worker migrations are applied and the v2 context endpoint, service token, TLS in
   non-development environments, database grants, relays and consumer are healthy.

Use the existing server verification rows and outboxes plus Redis stream/group inspection to verify
the drain. Do not reset a database, delete messages, migrate active claims, or disable the v1 worker
as part of this phase. Legacy columns remain until a later approved cleanup after the v1 drain.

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
