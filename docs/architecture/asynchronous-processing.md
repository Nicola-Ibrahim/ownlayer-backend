# Asynchronous processing

## Durable message flow

```mermaid
flowchart LR
    API["Facade / command handler"] -->|Aggregate state and outbox in one transaction| PG[("PostgreSQL")]
    Relay["Worker image outbox relay"] -->|Claim committed messages| PG
    Relay -->|Confirmed routed publish| RabbitMQ[("RabbitMQ command exchange")]
    RabbitMQ --> AppQueue["Application command queue"] --> General["Application TaskIQ workers"]
    RabbitMQ --> InfraQueue["Infrastructure command queue"] --> Infra["Provisioning TaskIQ workers"]
    General -->|Short state transactions| PG
    Infra -->|Short state transactions| PG
    Infra -->|Independent verification work| PG
    General -->|External effect| Providers["GitHub / Docker / registry"]
    Infra -->|External effect| Customer["Customer VPS / AWS"]
    Scheduler["Application scheduler"] --> RabbitMQ
    InfraScheduler["Provisioning scheduler"] --> RabbitMQ
    Relay -->|Confirmed result publish| ResultExchange[("RabbitMQ result exchange")]
    ResultExchange --> ResultQueue["Backend result queue"] --> Consumer["Backend result consumer"]
    Consumer -->|Apply Backend status| PG
```

Backend handlers commit business state and command messages in one transaction. Worker jobs commit
execution state and result messages in one transaction. A single relay in the Worker image claims
the canonical outbox, resolves every topic through the shared route map, publishes persistent
TaskIQ messages, waits for confirmation and mandatory routing, then marks each row published. The
shared claim lease and retry loop handle broker outages and relay crashes. Schedulers invoke
periodic maintenance and recovery handlers; Worker jobs own execution retry, while schedulers own
due and abandoned work recovery.

RabbitMQ has separate durable direct command and result exchanges. Durable quorum queues hold
application commands, infrastructure commands, verification results, delayed retries, and dead
letters. The result queue keeps its existing dead-letter target. Its delay queue routes back
through the result exchange. TaskIQ declares the command queues and their retry routes. Application and provisioning
workers consume command queues; the Backend consumer alone reads the result queue. TaskIQ publishes
persistent messages with publisher confirms and mandatory routing. A relay marks a message
published only after confirmation and successful routing. Temporary result-consumer failures use a
durable TTL retry queue; invalid results go to the result dead-letter queue. Quorum work and delay
queues use at-least-once dead-lettering with `reject-publish`.

Compose installs four non-administrator RabbitMQ users from explicit role URLs: outbox relay,
application Worker, provisioning Worker, and Backend result consumer. The relay can publish to
command and result exchanges but cannot consume. Each Worker can read only its own command queue.
The result consumer can read only the result queue and publish bounded retries through the default
exchange. No publisher, Worker, or consumer credential fallback is configured.

The default command queue remains `devops-hub:tasks` for persisted queue compatibility. To change
`TASKIQ_QUEUE_NAME`, stop command relays, schedulers, and workers, then inspect and drain the old
application, infrastructure, delay, and dead-letter queues. Confirm there are no ready or unacked
messages before changing the setting for every producer and consumer together.

The result exchange change requires a one-time drain of the old durable result queues before
deployment. Follow the [verification queue cutover runbook](../runbooks/verification.md) to drain
and recreate those queues without discarding pending messages.

## Atomic resource acceptance

```mermaid
flowchart TD
    Request[Request resource] --> Replay{Matching idempotency record?}
    Replay -->|Yes| Return[Return original operation]
    Replay -->|No| Construct[Construct Resource aggregate]
    Construct --> Lock[Lock project and quota rows]
    Lock --> Facts[Load environment and capacity facts]
    Facts --> Admit[Validate scope, lease, and capacity]
    Admit --> Persist[Persist Resource and Operation]
    Persist --> Reserve[Reserve quota capacity]
    Reserve --> Idempotency[Persist idempotency record]
    Idempotency --> Outbox[Persist operation message]
    Outbox --> Commit[Commit one Module transaction]
```

The repository returns locked project, environment, and capacity facts as `ResourceAdmission`. The
domain checks scope, lease, and capacity while the locks remain held. The handler rechecks
idempotency after the quota lock, then coordinates persistence of the resource, operation,
reservation, idempotency record, and outbox message in the same transaction. Matching retries
return the original operation; mismatched requests are rejected by comparing the persisted
resource specification and lease duration. Worker claims, completion, cancellation, retry
eligibility, and lifecycle changes use separate short transactions.

## Resource lifecycle

```mermaid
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
    Deleting --> Deleted
    CleanupFailed --> Deleting
    CleanupFailed --> Deleted
    Deleted --> Deleting: Late provider object found
```

Deletion is complete only after provider absence is confirmed and no provider operation remains
unresolved. A late provider object can reopen cleanup from `Deleted`; desired state remains deleted,
so the resource cannot return to a running state.

## Execution and recovery

```mermaid
sequenceDiagram
    participant T as TaskIQ subscriber
    participant H as Application execution handler
    participant DB as PostgreSQL
    participant P as Provider adapter
    T->>H: Operation / aggregate identifier
    H->>DB: Claim current generation and persist claim
    H->>P: Execute outside database transaction
    P-->>H: Observation / provider reference
    H->>DB: Revalidate claim and persist progress or terminal state
    alt Retryable failure or expired claim
        H->>DB: Persist bounded retry / recovery schedule
        Note over H,DB: Recovery handler rearms eligible PostgreSQL work and relay publishes the outbox message
    else Terminal outcome
        H->>DB: Persist result and release reservations as appropriate
    end
```

Task delivery may be repeated. Persisted operation IDs, idempotency records, expiring claims,
attempt limits, and generation fencing prevent a stale worker from overwriting newer state. Provider
calls run outside long database transactions. A crashed worker's claim expires and scheduled
recovery re-arms eligible work. An ambiguous external apply is not blindly repeated.

| Process | Queue / settings boundary |
| --- | --- |
| Application worker | Resources, builds, deployments, environments, source preparation, hosting mutations, repository creation, source imports, and reconciliation |
| Provisioning worker | Customer VPS verification/configuration and opt-in Terraform; separate queue and provider credentials |
| Outbox relay | Publishes all committed outbox rows through the shared route map; dedicated outbox DB role and publish-only broker identity |
| Application scheduler | Application retry, expiry, and recovery tasks |
| Provisioning scheduler | Customer infrastructure recovery |

These are separate processes, not bounded contexts or separate Worker images. See the [outbox
relay](../../worker/src/worker/outbox_relay.py), [authoritative route map](../../packages/shared/src/shared/messaging/routes.py),
and [scheduler selection](../../worker/src/worker/scheduler.py).

## Progress streams

```mermaid
sequenceDiagram
    participant UI as Frontend
    participant API as FastAPI SSE route
    participant H as HubFacade / scoped Get query
    participant DB as PostgreSQL
    UI->>API: Open authorized events URL
    loop Until terminal state or stream limit
        API->>H: Refresh current status and authorization
        H->>DB: Read project-scoped status
        DB-->>H: Current snapshot
        H-->>API: Result
        API-->>UI: SSE snapshot
    end
```

SSE reports current status; it is not the task broker and does not persist event history. Refresh
the status URL after reconnecting because intermediate snapshots can be missed. Resource operations
use PostgreSQL notifications with polling fallback; other streams poll their scoped read models.
GitHub workflow status and logs use their provider-specific queries. Facades yield typed progress
results; the FastAPI route performs JSON serialization at the HTTP presentation boundary.

Sources: [outbox model](../../packages/shared/src/shared/outbox/model.py) · [shared relay loop](../../packages/shared/src/shared/outbox/relay.py) · [worker jobs](../../worker/src/worker/jobs/) · [worker task modules](../../worker/src/worker/tasks/)
