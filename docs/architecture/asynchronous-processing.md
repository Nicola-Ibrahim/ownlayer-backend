# Asynchronous Processing

[Architecture index](../README.md)

Hub records durable operation state and typed execution messages in one PostgreSQL transaction. An independent relay claims committed outbox rows, publishes them to Redis Streams through Taskiq, and records the publication outcome. TaskIQ tasks resolve application execution handlers through Dishka; handlers enforce lifecycle rules and call provider adapters outside database transactions. PostgreSQL remains the source of truth for execution state.

```mermaid
flowchart LR
    Command[Command Handler] --> Domain[Domain behavior]
    Domain --> Persist[Aggregate repository + transactional outbox]
    Persist --> PostgreSQL[(PostgreSQL)]
    PostgreSQL --> Relay[Independent relay]
    Relay --> Redis[(Redis Streams)]
    Redis --> Task[TaskIQ task]
    Task --> Handler[Application execution handler]
    Handler --> Adapter[Provider adapter]
    Handler --> Persist
```

The API transaction ends before publication or provider work starts. The relay needs database and broker settings only and does not require customer credentials. The application Worker handles resource, build, deployment, environment, and source-control messages. A separate provisioning Worker and scheduler use their own broker queue and role-specific configuration for customer VPS and Terraform execution. These are execution roles, not bounded contexts.

The component-owned Worker image starts each TaskIQ worker as a separate container process. General workers use one child process with at most ten asynchronous tasks and no extra prefetch; the provisioning role is capped at two tasks. Both acknowledge Redis Stream deliveries after TaskIQ saves the result and allow up to 60 seconds for shutdown. Redis pending-message reclamation and PostgreSQL operation recovery remain in place, so duplicate delivery is possible and external effects rely on the existing claim, generation, and idempotency guards.

## Atomic resource acceptance

```mermaid
---
config:
  theme: dark
---
flowchart TB
    API["FastAPI"] --> M["HubFacade"] --> D["Mediator"] --> H["RequestResourceHandler"]
    H -->|Construct aggregate| Domain["ResourceLifecycle"]
    H -->|Accept request| R["SQLAlchemyResourceRepository"]
    R -->|Enqueue resource operation| O["Outbox Helper"]
    subgraph TX["Single PostgreSQL Transaction"]
        Resource[("Resource")]
        Operation[("Operation")]
        Reservation[("Reservation")]
        Idempotency[("Idempotency Record")]
        Outbox[("Outbox Message")]
    end
    R --> Resource
    R --> Operation
    R --> Reservation
    R --> Idempotency
    O --> Outbox
    M -.->|Controls commit or rollback| TX
    classDef transaction fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class Resource,Operation,Reservation,Idempotency,Outbox transaction
```

The repository locks the project and quota rows and reads project configuration, environment existence, and current reservations into `ResourceAdmission`. The domain validates those facts and applies the capacity invariant while the locks remain held in the Module transaction. The handler rechecks idempotency after the quota lock, then coordinates persistence of the resource, operation, reservation, idempotency record, and outbox message. Resource operation claims, heartbeats, completion, cancellation, retry eligibility, and lifecycle transitions are represented by domain behavior and persisted in short worker transactions.

## GitHub webhook cleanup

The public `/api/v1/webhooks/github` endpoint checks the request-size limit and validates GitHub's SHA-256 signature using `BACKEND_GITHUB_WEBHOOK_SECRET`. A signed pull-request close event is dispatched as an internal Hub command. OPA authorizes that system action, and the Module commits an outbox message with the GitHub delivery UUID as its idempotency key. The worker relay publishes the message to Taskiq, where the environment worker finds matching preview instances and invokes the normal transactional cleanup handler. The API does not import Taskiq; the scheduled pull-request poller remains a recovery path for missed webhook deliveries.

Each image build attempt has a configurable execution deadline through `BACKEND_BUILD_EXECUTION_TIMEOUT_SECONDS` (default 1800 seconds, maximum 14400). The deadline covers source retrieval and remote BuildKit execution. A timeout cancels the active provider call, records a retryable `build_execution_timeout`, and uses the existing retry, claim, and generation fencing behavior.

## Repository source preparation

`POST /api/v1/projects/{project_id}/source-preparations` (with the repository ID in the validated request body) accepts a connected repository reference and writes a `SourcePreparation` aggregate plus its generation-keyed outbox message in the same Module transaction. The worker claims the operation with a lease, resolves the reference to an immutable commit, downloads only that commit's archive, verifies the returned revision, and performs bounded archive and manifest inspection without running repository code. The result is retained in PostgreSQL and can be read from `GET /api/v1/projects/{project_id}/source-preparations/{preparation_id}`. Claim fencing, retry generations, deadlines, and a recovery sweep handle duplicate delivery and worker interruption. OPA checks project membership, repository access, target existence, and project isolation before either route reaches its handler. GitHub hosting-configuration publication compares proposed files with the default branch and leaves existing customer files untouched; conflicting generated paths fail closed for review.

## Resource request sequence

```mermaid
---
config:
  theme: dark
---
sequenceDiagram
    participant API as API
    participant M as HubFacade
    participant U as UnitOfWork
    participant H as Request Handler
    participant E as ResourceLifecycle
    participant A as ResourceAdmission
    participant R as ResourceRepository
    participant O as Outbox Helper
    participant DB as PostgreSQL
    API->>M: Request temporary database
    M->>M: Authenticate through Identity
    M->>U: Run action callback
    U->>DB: Begin transaction
    U->>M: Execute callback
    M->>M: Resolve facts and evaluate OPA
    M->>H: Dispatch via Mediator
    H->>R: Check idempotency
    R->>DB: Find previous request
    alt Existing matching request
        R-->>H: Existing operation
        H-->>M: Existing acceptance result
    else New request
        H->>E: Construct resource lifecycle
        E-->>H: Validated resource
        H->>R: lock_admission
        R->>DB: Lock project and quota rows; load environment and usage facts
        R-->>H: Locked ResourceAdmission facts
        H->>R: Recheck idempotency under the quota lock
        R-->>H: No prior request
        H->>A: Validate scope and capacity facts
        H->>R: add_resource and add_operation
        R->>DB: Persist resource and operation
        H->>R: reserve_capacity
        R->>DB: Persist reservation
        R->>DB: Persist idempotency record
        R->>O: Enqueue resource operation
        O->>DB: Insert outbox message
        R-->>H: Accepted operation
        H-->>M: Acceptance result
    end
    M-->>U: Callback result
    U->>DB: Commit
    U-->>M: Committed result
    M-->>API: Result.ok(accepted)
```

Conflicting idempotency keys, admission failures and other expected errors abort the transaction. A matching request may be returned on the second idempotency check as well.

## Outbox and Taskiq topology

```mermaid
---
config:
  theme: dark
---
flowchart TB
    API["Control Plane API"]
    subgraph DB["PostgreSQL"]
        Resource[("Resources")]
        Operation[("Operations")]
        Outbox[("Outbox Messages")]
    end
    API -->|Atomic acceptance transaction| DB
    Relay["Independent Relay Process"] -->|Claim committed messages| Outbox
    Relay -->|Publish with stable task ID| Redis[("Redis Streams / Taskiq")]
    subgraph Worker["Taskiq Worker Process"]
        Executor["Resource Operation Task"]
        Recovery["Recovery Task"]
        Reconcile["Provider Reconciliation Task"]
    end
    Scheduler["Taskiq Scheduler"] -->|Recovery and maintenance tasks| Redis
    Redis -->|Recovery task| Recovery
    Redis -->|Reconciliation task| Reconcile
    Redis -->|Operation ID| Executor
    Executor -->|Claim and validate| Operation
    Executor -->|Provision / Inspect / Delete| Docker["Docker Provider"]
    Executor -->|Persist outcome| DB
    Recovery -->|Find recoverable operations| Operation
    Recovery -->|Rearm messages| Outbox
    Reconcile -->|Discover owned provider resources| Docker
    Reconcile -->|Reconcile observed IDs| DB
    classDef service fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    class Relay,Executor,Recovery,Scheduler service
```

The relay runs as a separate continuously polling process; the scheduler does not publish outbox messages. The scheduler triggers recovery, resource-expiration, and provider-reconciliation tasks. Provider discovery and candidate loading happen outside state-update transactions. Each provider reconciliation pass loads candidates for that target only, so one adapter cannot schedule inspection work for resources owned by another provider. `ResourceWorkerHandler` decides whether a late provider object needs cleanup or a ready resource needs inspection; the persistence adapter applies the accepted transition with revision and operation checks and records unknown provider objects.

## Progress streams

Progress endpoints expose authorized, current-state snapshots for resource operations, builds, managed deployments, source preparations, preview environment instances, VPS verification, VPS configuration, and Terraform runs. They use the existing scoped Get queries; each refresh re-resolves authorization and object scope. VPS operation streams also pin the accepted operation ID, so a later server operation cannot silently take over an older stream. A revoked or expired authorization closes an already-open stream without sending further state.

Snapshots are emitted as `resource.snapshot`, `build.snapshot`, `deployment.snapshot`, `source_preparation.snapshot`, `environment_instance.snapshot`, `server_verification.snapshot`, `server_configuration.snapshot`, or `terraform_run.snapshot`. Terminal states use the corresponding `.terminal` event. A `Last-Event-ID` equal to the current snapshot revision suppresses that snapshot on reconnect. IDs are deterministic hashes of serialized snapshot content; there is no event log and reconnecting clients can miss intermediate states. Clients should use the status URL in accepted responses for authoritative recovery and treat SSE as a notification channel. Streams send keep-alives, close on terminal state or disconnect, and have bounded lifetimes (15 minutes by default, 30 minutes for Terraform). Resource operation updates use PostgreSQL notifications with scoped polling fallback; other streams poll their authorized query at a two-second interval.

Every accepted asynchronous response includes a `status_url` and `events_url`; the status URL is also returned as the HTTP `Location` header. The Nginx hosting configuration routes these exact event paths to FastAPI with buffering and caching disabled and timeouts long enough for the longest stream. Browser authentication cookies and normal request headers continue to pass through the proxy.

## Outbox relay

```mermaid
---
config:
  theme: dark
---
sequenceDiagram
    participant B as Redis
    participant R as Independent Relay
    participant DB as PostgreSQL
    loop Until graceful shutdown
        R->>DB: Poll and claim due messages
        alt No due messages
            R->>R: Wait for poll interval
        else Claimed messages
    rect rgba(59,130,246,0.10)
            R->>DB: Commit claims and release row locks
    end
    R->>B: Publish messages with stable task IDs
    alt Publication succeeds
        B-->>R: Publication completes
        R->>DB: Mark published in short transaction
    else Publication fails
        R->>DB: Reset pending with retry delay
    end
        end
    end
```

The relay claims at most 16 messages per short transaction and publishes each claimed chunk concurrently, so a large configured batch does not leave later messages waiting behind serial broker calls. Each publish has a timeout at half the claim lease; failure or timeout resets the row with a safe error code and retry delay, while success is marked with the same claim token. Stable task IDs and worker idempotency are still required because a timeout can leave the broker outcome uncertain. Publication and delivery may occur more than once. Claim tokens, leases and operation identity support safe retries; they do not provide exactly-once delivery.

## Customer VPS verification

Registering a customer VPS stores only an organization- and server-bound encrypted SSH key. A verify request creates a `customer_vps_verifications` operation and its outbox message in the same API action transaction, then returns `202 Accepted` with the operation ID. Clients can read the latest verification state under the same organization and server scope. The operation has a 15-minute deadline, three bounded attempts, expiring claims, and a recovery task.

VPS verification is published to a dedicated Redis stream consumed by the provisioning Worker role. That process needs database, queue, and customer SSH credential-key settings; it does not need the application worker's AWS, Docker, registry, or GitHub credentials. It resolves the organization-bound key and server facts in a short transaction, performs pinned-host-key SSH outside the transaction, then persists the server inspection and operation result in a new transaction. Disconnecting a server cancels its active verification and removes its encrypted key in the same action transaction. DNS is resolved to public IP addresses before connecting, and the worker invokes only the fixed read-only inspection probe.

## Customer VPS runtime configuration

An organization administrator may request the fixed Docker Engine and Compose v2 playbook for a verified VPS. The command stores a `customer_vps_configurations` operation and its outbox message in the same action transaction. The isolated provisioning Worker claims the operation, reloads the organization-owned server and encrypted SSH credential, commits, then runs the version-controlled Ansible playbook outside the database transaction. Ansible gets a temporary private key, an ephemeral `known_hosts` file produced by matching the registered host-key fingerprint, and an inventory limited to the single resolved public IP. The playbook has a 30-minute process timeout, a 64 KiB cap for each output stream, and emits no remote output into application logs. A two-hour operation deadline, three attempts, expiring claims, recovery, stable outbox IDs, and generation fencing support retry after partial idempotent configuration. A running configuration prevents management disconnection until it finishes; queued configuration is cancelled when management is disconnected. The playbook aborts when it finds unowned Docker/Podman packages, files, service state or data. For an owned runtime it configures UFW conservatively, installs Docker Engine and Compose, provisions a separate deployment SSH identity, and starts that identity’s rootless Docker daemon. Existing rootful runtime markers are rejected before mutation; the service and its data must be migrated deliberately before reconfiguration. The hosting blueprint PR includes PostgreSQL custom-format backup and restore scripts with restrictive local file permissions and explicit destructive confirmation. The generated deployment workflow installs daily systemd user timers for local backups. Off-site transfer, backup encryption, retention, alerting, and restore rehearsal remain the customer's responsibility.

## Resource worker execution

```mermaid
---
config:
  theme: dark
---
sequenceDiagram
    participant B as Redis
    participant W as ResourceWorkerHandler
    participant Q as ProvisioningQueue
    participant S as ExpirationSweep task
    participant G as EffectGuard
    participant DB as PostgreSQL
    participant P as Docker Provider
    S->>W: Run expiry orchestration
    W->>Q: Find expired resource candidates
    Q->>DB: Short locked read transaction
    Q-->>W: Resource and deletion-operation snapshots
    W->>W: Apply lease-expiry domain transition
    W->>Q: Persist deletion intent with expected revisions
    Q->>DB: Lock, compare, save, and enqueue atomically
    B->>W: Resource operation ID via Taskiq task
    W->>Q: Claim operation
    Q->>DB: Short persistence transactions
    Q-->>W: Job or no eligible operation
    alt Job claimed
        par Provider effect
            W->>G: Acquire resource effect guard
            G->>DB: Acquire advisory lock
            alt Guard acquired and job valid
                W->>Q: Load claim-fenced domain snapshot
                Q->>DB: Short locked read transaction
                Q-->>W: Resource, operation, and database time
                W->>W: Decide whether execution is still valid
                W->>P: Provision, inspect or delete
                P-->>W: Provider outcome
                W->>W: Apply success or deletion domain behavior
                W->>Q: Persist transition using expected snapshots
                Q->>DB: Lock, compare, persist, and enqueue atomically
            else Guard unavailable or provider failure
                Note over W,Q: ProviderFailure is handled by worker
            end
            W->>G: Exit guard context
            G->>DB: Release advisory lock if acquired
            opt ProviderFailure raised
                W->>Q: Load claim-fenced failure snapshot
                Q->>DB: Short locked read transaction
                W->>W: Apply retry, failure, and cleanup policy
                W->>Q: Persist operation and resource changes
                Q->>DB: Lock, compare, persist, and enqueue atomically
            end
        and Lease heartbeat
            loop While processing
                W->>Q: Renew claim heartbeat
                Q->>DB: Short transaction
            end
        end
        W->>W: Stop heartbeat
    else No eligible operation
        W->>W: Return without provider execution
    end
```

If a claimed operation becomes invalid, the worker skips the provider effect. Claim, heartbeat, expiry and reconciliation decisions use PostgreSQL time sampled after the relevant row locks are acquired. The guard holds a PostgreSQL connection for its advisory lock, but does not keep a long-running state-update transaction open. Recovery tasks handle interrupted operations. Claims, generation checks and verified provider cleanup protect state transitions. A ready resource owns its validated endpoint in domain state; leaving the ready state clears the endpoint so connection reads cannot expose it during cleanup.

Expiration sweeping and provider reconciliation are separate scheduled Taskiq operations. They are not run before individual resource operations. Expiry handling, operation claiming, pre-execution cancellation, ready observations, provider failures, deletion confirmation, and provider-reconciliation decisions are orchestrated by `ResourceWorkerHandler`: it loads claim- or revision-fenced domain snapshots, applies `Resource` and `ResourceOperation` behavior, then asks the persistence adapter to compare and persist the proposed transition. Resource state, operation state, cleanup of credentials and reservations, and any required outbox wake-up are committed atomically. The worker decides due eligibility from the timestamp observed after acquiring candidate locks; claim persistence revalidates the operation revision, active claim, and execution deadline after acquiring its own locks. A worker whose claim expires or whose operation changes cannot start provider work. Provider discovery runs outside database state-update transactions.

## Resource lifecycle

```mermaid
---
config:
  theme: dark
---
stateDiagram-v2
    [*] --> Pending
    Pending --> Provisioning
    Pending --> Failed
    Pending --> Deleting
    Provisioning --> Ready
    Provisioning --> Failed
    Provisioning --> Deleting
    Ready --> Failed
    Ready --> Deleting
    Failed --> Deleting
    Deleting --> CleanupFailed
    CleanupFailed --> Deleting
    Deleting --> Deleted: Verified absence and no unresolved operations
    Deleted --> Deleting: Late provider object discovered
```

These are allowed observed-state transitions defined by the domain. Desired state and lease rules impose additional constraints. Lease renewal does not itself require a state transition. Quota and credential cleanup depend on confirmed provider absence and resolved operations.

Database resources can use a local Docker Engine, an operator-configured remote Docker Engine over verified HTTPS/mTLS, or an opt-in private AWS RDS target. RDS worker operations use the AWS default credential chain, ownership tags, encrypted storage, private subnet groups, configured security groups, verified TLS for role bootstrap, and explicit deletion confirmation. RDS target provisioning receives a two-hour domain deadline to cover database availability waits; ordinary targets retain the five-minute default. RDS is supported for standalone resource requests, not as a Docker preview dependency because the current deployment runtime cannot attach the RDS target's private VPC network. RDS adapter tests use fake AWS and PostgreSQL clients; no live AWS account was available for integration verification. Resource workers route durable jobs by the accepted target ID and fail closed when no matching provider is configured. When no resource provider is enabled, resource worker tasks stay inactive and do not require provider credentials; enabling a provider with incomplete configuration still fails fast. The catalog also supports an optional AWS EC2 virtual-machine target: its adapter validates the approved AMI owner, private subnet, security-group rules, instance profile, metadata settings, encrypted root volume, and ownership tags before returning a private endpoint. Cleanup searches all owned prior generations, discovers tagged EBS volumes independently of their instance, and keeps the durable deletion operation pending until EC2 confirms those volumes are absent. The EC2 target is disabled by default and requires operator-supplied region, image, network, capacity, and IAM configuration. A project-scoped query exposes the ready VM's private host and port only to its owner or a project admin. It does not create an SSH or Session Manager session; private routing and access credentials must be configured by the operator. Unit tests use a fake EC2 client; no AWS account or live EC2 environment was available for integration verification.

Build acceptance pins a GitHub commit and writes the build row and generation-keyed outbox message in the action transaction. API requests with a project service verify repository ownership and pin its immutable configuration revision. Those service builds use customer-owned GitHub Actions by default; builds without a service and preview builds retain the optional Hub-managed BuildKit strategy. Outbox routing selects the worker from the persisted strategy. The customer workflow task records its external execution state in short transactions, dispatches and polls GitHub outside transactions, and recovers active runs through the outbox. It correlates the workflow run title and terminal GitHub Deployment payload with the exact build, source commit, configuration digest, workflow run ID, and immutable GHCR digest before completing a Build. A missing run times out as a failed build; a dispatch response alone never signals success. Hub-managed workers and recovery queries exclude customer workflow builds. Build get/list contracts expose strategy and observed run ID. Terminal builds can be retried with a new generation; retrying a failed preview build reopens its matching failed environment in the same Module transaction. Managed build cancellation revokes its persisted claim. Customer workflow cancellation is written to the outbox in the cancellation transaction, retried by the worker recovery sweep, and confirmed only after GitHub reports the run terminal or absent; retries are blocked until confirmation. Operators must enforce host-level network egress controls for managed builds. Both strategies have unit and fake-provider coverage, but neither live GitHub execution nor live builder/registry interactions have been verified.

Docker SDK calls run on worker threads because the SDK is synchronous. If a worker coroutine is cancelled, the adapter signals active build streams where supported and waits for the SDK thread to finish cleanup before propagating cancellation. This keeps the per-operation effect guard held until an in-flight create or delete call has stopped, avoiding overlap with a retry or cleanup attempt.

Preview requests create an exact-commit build and an environment instance. They may include a PostgreSQL dependency and validated deployment plan. Workers record build and resource readiness in short transactions; when both prerequisites are ready, a stable outbox handoff creates and schedules the deployment. Before creating that deployment, the worker verifies that the build's project, repository, and source revision match the preview environment; a mismatch fails the environment without deploying the image. The dedicated remote Docker runtime deploys digest-pinned images on internal-only per-generation networks behind operator-managed HTTPS ingress, verifies health, then retires older generations. Environment deletion and expiry schedule child cleanup and only complete after provider absence is confirmed. A periodic GitHub poll requests cleanup when a recorded pull request closes. Runtime secret resolution revalidates the database resource's project/environment association and readiness in a short transaction, then injects the decrypted connection string directly into the workload. Secret values do not enter deployment state, outbox payloads, or API responses. The complete preview flow is covered by unit and mocked-adapter tests; live remote Docker, registry, ingress, and end-to-end preview execution remain unverified. The progress-stream section below lists all supported SSE status streams; each refresh uses its authorized Get query, and event history is not persisted. GitHub workflow runs remain available through scoped status and log queries.

The FastAPI VPS blueprint generates customer-owned GitHub Actions build and deployment workflows. Build acceptance persists an outbox message; the worker dispatches the build, releases its claim, polls GitHub between observations, and accepts a terminal result only when the workflow run, source commit, configuration digest, and immutable GHCR image digest match the durable Build. Persistent deployment acceptance follows the same dispatch-and-observe pattern without holding a claim across the external workflow. The deployment workflow targets the selected development or production VPS, deploys the accepted image digest, checks HTTPS health, and reports a correlated terminal GitHub Deployment record. Hub validates that record and the external workflow run before persisting Deployment success and updating the service's active release. Production execution uses GitHub environment reviewers. These customer-provider paths have unit and fake-provider coverage; live GitHub and customer VPS execution have not been verified.

A preview request may also specify one PostgreSQL version and an optional deployment plan. The preview handler invokes the resource request handler in the same Module action, so environment state, resource and operation rows, quota reservation, idempotency record, and provisioning outbox message commit atomically. The environment stores the requested database version and resource association; the resource worker persists readiness back to the environment aggregate even if the build is still running. When the optional deployment plan exists, deployment admission waits for both build and resource readiness; a stable transactional-outbox message is enqueued by whichever worker confirms the final prerequisite. The preview worker creates the deployment and its execution outbox message atomically. Before execution, the worker re-reads the project-scoped environment and resource associations in a short transaction, confirms the deployment and database resource are associated and ready, then decrypts the database credentials and supplies `DATABASE_URL` directly to the workload container. Secret values do not enter deployment state, outbox payloads, or API responses.

Generic resource requests resolve an operator-configured `InfrastructureTarget` and require the selected catalog option’s capability before admission. Supported kinds are PostgreSQL databases on Docker or AWS RDS, and (when explicitly enabled and configured) AWS EC2 virtual machines. Docker, RDS, and EC2 provider configuration is optional and disabled by default. Durable worker jobs carry the accepted target ID; a worker without a matching provider fails closed and records the failure for normal cleanup/retry handling.

Repository source preparation resolves a requested ref to an immutable Git commit and inspects its bounded archive without executing repository code. The resulting Dockerfile, FastAPI entry-point, dependency-manifest, workflow, and deployment-file facts are stored on the durable preparation. Blueprint selection is project- and repository-scoped and pins that preparation ID and commit SHA on onboarding. When more than one FastAPI entry point or dependency manifest is detected, the customer can resubmit preparation with `application_module` and `dependency_manifest_path`. The configuration renderer preserves detected customer Dockerfiles and omits already-present workflow and deployment files; when no Dockerfile exists, it uses the versioned FastAPI application template to add one. The proposal is published for review through GitHub, and the accepted pull request revision remains recorded on onboarding.

Sources: [Request handler](../../src/hub/application/resources/request_resource.py) · [Resource repository](../../src/hub/infra/persistence/repositories/resource.py) · [Relay](../../src/shared/outbox/relay.py) · [Resource worker](../../src/hub/application/resources/provisioning.py) · [Lifecycle](../../src/hub/domain/resources/resource.py)
