# System overview

## System context

```mermaid
flowchart TB
    User["Developer / organization administrator"] --> Frontend["External Ownlayer frontend"]
    Frontend -->|HTTP, JSON, SSE| Ownlayer["Ownlayer control plane"]
    Ownlayer -->|App authorization, repositories, workflows| GitHub["GitHub"]
    Ownlayer -->|Provisioning and workload operations| CustomerInfra["Customer VPS / AWS / Docker targets"]
    CustomerInfra -->|Application runtime and data| Customer["Customer application users"]
    classDef system fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class Ownlayer system
```

Ownlayer coordinates customer-owned source and infrastructure. The frontend is maintained
separately. GitHub hosts source and customer delivery workflows; customer targets run workloads
and retain application data.

## Runtime containers

```mermaid
flowchart TB
    Frontend["External frontend"] --> API["FastAPI container: Identity and Hub"]
    API --> OPA["OPA policy container"]
    API --> DB[("PostgreSQL control-plane state")]
    API --> GitHub["GitHub API / App"]
    Migration["One-shot migration process"] --> DB

    Relay["Outbox relay process"] -->|Claim committed messages| DB
    Relay --> Redis[("Redis Streams / TaskIQ")]
    Redis --> General["Application worker process"]
    Redis --> LocalDocker["Optional local Docker worker process"]
    Redis --> Provisioning["Provisioning worker process"]
    Scheduler["Application scheduler"] --> Redis
    InfraScheduler["Provisioning scheduler"] --> Redis
    General --> DB
    Provisioning --> DB
    General --> Providers["GitHub, Docker, registry providers"]
    Provisioning --> CustomerTargets["Customer VPS / AWS"]
    classDef runtime fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    classDef data fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class API,Relay,General,LocalDocker,Provisioning,Scheduler,InfraScheduler runtime
    class DB,Redis data
```

Identity and Hub are logical components inside the API process. The application worker, optional
local-Docker worker, provisioning worker, relay, and schedulers are independent processes. Worker
roles may use the same Worker image while retaining separate configuration, queue routing, and
provider permissions. The default local Compose stack and profiles are defined in [`compose.yaml`](../../compose.yaml).

| Image | Processes / responsibility |
| --- | --- |
| API | FastAPI; also runs the one-shot Alembic migration command |
| Worker | TaskIQ worker roles, relay, and scheduler processes |
| OPA | Authorization policy service |

Sources: [API composition](../../src/api/composition.py) · [Worker composition](../../src/worker/composition.py) · [Compose](../../compose.yaml)
