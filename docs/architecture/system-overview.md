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

## Local runtime containers and processes

```mermaid
flowchart TB
    Frontend["External frontend"] --> API["API container: FastAPI / Identity / Hub"]
    API --> OPA["OPA container: policy evaluation"]
    API --> DB[("PostgreSQL control-plane state")]
    API --> GitHub["GitHub API / App"]
    Migration["One-shot migration container"] --> DB
    Migration -->|Must succeed before API starts| API

    subgraph Images["Built images, not running processes"]
        APIImage["API image"]
        WorkerImage["Worker image"]
        OPAImage["OPA image"]
    end
    APIImage -.->|runs as| API
    APIImage -.->|runs as| Migration
    OPAImage -.->|runs as| OPA

    Relay["API command relay process"] -->|Claim Backend outbox rows| DB
    Relay -->|Publish durable tasks| RabbitMQ[("RabbitMQ command exchange")]
    RabbitMQ --> Choice{"Choose one application worker"}
    Choice -->|Default local stack| General["Application worker process"]
    Choice -->|local-docker profile; worker scaled to zero| LocalDocker["Alternative local Docker worker process"]
    WorkerImage -.->|runs as| General
    WorkerImage -.->|runs as| LocalDocker
    LocalDocker -->|Explicit host Docker socket mount| HostDocker["Host Docker Engine"]

    RabbitMQ -->|Infrastructure command queue| Provisioning["Provisioning worker process"]
    WorkerResultRelay["Worker result relay process"] -->|Claim Worker outbox rows| WorkerDB[("PostgreSQL Worker state")]
    WorkerResultRelay -->|Publish trusted results| ResultExchange[("RabbitMQ result exchange")]
    ResultExchange --> ResultConsumer["Backend result consumer"] --> DB
    AppScheduler["Application scheduler process"] -->|Schedule tasks| RabbitMQ
    InfraScheduler["Optional provisioning scheduler process"] -->|Schedule tasks| RabbitMQ
    WorkerImage -.->|runs as| Provisioning
    APIImage -.->|runs as| Relay
    APIImage -.->|runs as| ResultConsumer
    WorkerImage -.->|runs as| WorkerResultRelay
    WorkerImage -.->|runs as| AppScheduler
    WorkerImage -.->|runs as| InfraScheduler
    General --> DB
    LocalDocker --> DB
    Provisioning --> DB
    General --> Providers["Enabled application and resource providers"]
    LocalDocker --> Providers
    Provisioning --> CustomerTargets["Customer VPS / AWS"]
    classDef runtime fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    classDef data fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class API,Migration,OPA,Relay,ResultConsumer,General,LocalDocker,Provisioning,WorkerResultRelay,AppScheduler,InfraScheduler runtime
    class DB,WorkerDB,RabbitMQ,ResultExchange data
```

Identity and Hub are logical components inside the API process. The default application worker
and local Docker worker are alternatives: `scripts/dev.sh up --local-docker` scales `worker` to
zero before starting the profile worker. The local Docker worker receives an explicit host socket
mount. Provisioning roles are optional. The image nodes are build artifacts; each worker, relay,
and scheduler shown is a separate process/container using its owning runtime image. See
[`compose.yaml`](../../compose.yaml).

| Image | Processes / responsibility |
| --- | --- |
| API | FastAPI; the one-shot migration container uses this image with a different command |
| Worker | TaskIQ worker roles, Worker result relay, and scheduler processes |
| OPA | Authorization policy service |

Sources: [API composition](../../backend/src/api/composition.py) · [Worker composition](../../worker/src/worker/composition.py) · [Compose](../../compose.yaml)
