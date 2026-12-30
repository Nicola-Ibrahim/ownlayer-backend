# Asynchronous processing

## Durable message flow

```mermaid
flowchart LR
    API["Facade / command handler"] -->|Aggregate state and outbox in one transaction| PG[("PostgreSQL")]
    Relay["Command outbox relay"] -->|Claim committed messages| PG
    Relay -->|Confirmed routed publish| RabbitMQ[("RabbitMQ command exchange")]
    RabbitMQ --> AppQueue["Application command queue"] --> General["Application TaskIQ workers"]
    RabbitMQ --> InfraQueue["Infrastructure command queue"] --> Infra["Provisioning TaskIQ workers"]
    General -->|Short state transactions| PG
    Infra -->|Short state transactions| PG
    General -->|External effect| Providers["GitHub / Docker / registry"]
    Infra -->|External effect| Customer["Customer VPS / AWS"]
    Scheduler["Application scheduler"] --> RabbitMQ
    InfraScheduler["Provisioning scheduler"] --> RabbitMQ
```

The API commits business state and a required outbox message atomically. The independent relay
claims committed rows, publishes them to the application or provisioning broker, and records the
result. It needs database and broker settings, not customer-provider credentials. Schedulers invoke
periodic maintenance and recovery handlers. Those handlers persist retry messages when needed; the
relay publishes the resulting outbox rows.

RabbitMQ uses one durable direct exchange and three durable quorum queues: application commands,
infrastructure commands, and verification results. Application and provisioning workers consume
only their own command queue; the Backend result consumer is the only result-queue consumer. TaskIQ
publishes persistent messages with publisher confirms. The outbox relay marks a message published
only after confirmation and successful routing. Temporary result-consumer failures use a durable
TTL retry queue; invalid results go to the dead-letter queue. Quorum work and delay queues use
at-least-once dead-lettering with `reject-publish`, so TTL delivery and terminal dead-lettering
retain their source message until RabbitMQ confirms transfer to the target queue.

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
| Relay | Routes messages to both brokers; no customer credentials |
| Application scheduler | Application retry, expiry, and recovery tasks |
| Provisioning scheduler | Customer infrastructure recovery |

These are separate processes, not bounded contexts or separate Worker images. See [runtime
composition](../../src/worker/composition.py), [relay](../../src/worker/relay.py), and
[scheduler selection](../../src/worker/scheduler.py).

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

Sources: [outbox model](../../src/shared/outbox/model.py) · [worker relay](../../src/worker/relay.py) · [worker jobs](../../src/worker/jobs/) · [worker task modules](../../src/worker/tasks/)
