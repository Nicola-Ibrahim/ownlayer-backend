# Deployment architecture

## Lifecycle ownership

| Lifecycle | Configuration | Owner |
| --- | --- | --- |
| Ownlayer platform infrastructure | `deployment/terraform/`, `deployment/ansible/`, monitoring and operations scripts | Platform operators |
| Ownlayer image release | `.github/workflows/release.yml`, API/Worker/OPA Dockerfiles | CI and release workflow |
| Customer infrastructure execution | `worker/src/worker/templates/`, Hub use cases and isolated provisioning workers | Customer-approved Hub operations |

Shared application hosting templates live under [`backend/src/hub/infra/hosting/templates`](../../backend/src/hub/infra/hosting/templates/).
Do not treat customer assets as Ownlayer platform deployment configuration.

## Local Compose

```mermaid
flowchart LR
    Developer --> Doppler
    Doppler --> Compose["Local Compose"]
    subgraph Images["Images built by Compose"]
        APIImage["API image"]
        WorkerImage["Shared Worker image"]
        OPAImage["OPA image"]
    end
    Compose --> API["API container"]
    Compose --> Migration["One-shot migration container"]
    APIImage -.->|runs as| API
    APIImage -.->|runs as| Migration
    OPAImage -.->|runs as| OPA
    Migration --> PG[("Local PostgreSQL")]
    Migration -->|Success required before API starts| API
    API --> OPA["OPA"]
    API --> PG
    API --> GitHub["GitHub"]
    APIImage -.->|runs as| ResultConsumer["Backend result consumer"]
    ResultConsumer --> PG
    RabbitMQ -->|Result queue| ResultConsumer
    Relay["Independent outbox relay"] -->|Claim committed rows| PG
    Relay -->|Publish durable tasks| RabbitMQ[("Local RabbitMQ / TaskIQ")]
    RabbitMQ --> Choice{"Exactly one application worker"}
    Choice -->|Default stack| Worker["Default application worker"]
    Choice -->|local-docker profile; scales worker to zero| LocalDocker["Alternative local Docker worker"]
    WorkerImage -.->|runs as| Worker
    WorkerImage -.->|runs as| LocalDocker
    LocalDocker -->|Explicit host socket mount| HostDocker["Host Docker Engine"]
    AppScheduler["Application scheduler"] -->|Schedule tasks| RabbitMQ
    RabbitMQ -->|Infrastructure command queue| Provisioning["Provisioning worker"]
    InfraScheduler["Provisioning scheduler"] -->|Schedule tasks| RabbitMQ
    WorkerImage -.->|runs as| Relay
    WorkerImage -.->|runs as| AppScheduler
    WorkerImage -.->|runs as| Provisioning
    WorkerImage -.->|runs as| InfraScheduler
    Worker --> PG
    LocalDocker --> PG
    Provisioning --> PG
    Worker --> Providers["Enabled application and resource providers"]
    LocalDocker --> Providers
    Provisioning --> Customer["Customer VPS / AWS"]
```

`compose.yaml` is for local development and integration testing only. It builds API, Worker, and
OPA images. The one-shot migration container uses the API image with a migration command. The
default application worker and local Docker worker are mutually exclusive; when enabled in
Doppler, `scripts/dev.sh start` scales the default `worker` service to zero and mounts the host Docker
socket only into the alternative worker. Relay and each scheduler are independent containers using
the shared Worker image. The result consumer runs Backend code in a separate process so result
handling and acknowledgement do not share the API server lifecycle. PostgreSQL and RabbitMQ are
local containers with persistent volumes.
See the [local runbook](../runbooks/local-development.md).

## Single-VPS target

```mermaid
flowchart TB
    Internet --> Nginx["Nginx on VPS: TLS and public ingress"]
    subgraph VPS["Single VPS"]
        Nginx --> Frontend["External frontend process on :3000"]
        Nginx --> API["Backend API container"]
        API --> OPA["OPA container"]
        API --> PG[("PostgreSQL container")]
        MQ[("RabbitMQ container")]
        AppWorker["Worker image: application role"] --> PG
        AppWorker --> MQ
        Provisioning["Worker image: provisioning role"] --> PG
        Provisioning --> MQ
        Relay["Worker image: outbox relay"] --> PG
        Relay --> MQ
        Consumer["Backend image: result consumer"] --> PG
        Consumer --> MQ
        Schedulers["Worker image: application and provisioning schedulers"] --> MQ
        PG --> Volume["Persistent database volume"]
        MQ --> QueueVolume["Persistent broker volume"]
    end
    AppWorker --> Customer["Approved customer GitHub targets"]
    Provisioning --> CustomerInfra["Approved customer VPS / AWS targets"]
    PG -.-> Backup["Encrypted off-host backups"]
```

This is the intended single-host placement, not a production deployment configuration. `compose.yaml`
remains local development and integration tooling. The repository has host bootstrap and Nginx
configuration, but no production process supervisor or release rollout that installs and starts the
API, Worker, OPA, PostgreSQL, and RabbitMQ containers. The frontend is external to this repository.
Production secret injection and tested off-host backup/restore for this stack also remain to be
implemented. Keep PostgreSQL and RabbitMQ on the private container network with no public ports.
Do not mount the host Docker socket into the normal Worker; keep local Docker provisioning disabled
unless a separately isolated provider endpoint is configured.

| Image | Process roles | Runtime configuration boundary |
| --- | --- | --- |
| API | FastAPI and result consumer | Backend settings, database role, and role-scoped broker credentials |
| Worker | Application/provisioning workers, unified outbox relay, schedulers | One image with process-specific settings and database/broker roles |
| OPA | Policy service | Versioned policy bundle in the image |

Runtime images stay environment-independent. Local Compose forwards explicitly mapped variables
from host Doppler; production must inject each process's settings independently of image builds.

## Transitional EC2 configuration

[`deployment/terraform/aws-platform`](../../deployment/terraform/aws-platform/) retains a
single-host EC2 configuration with encrypted EBS, ECR, S3 state bootstrap and backup resources,
IAM/OIDC, and optional private RDS. RabbitMQ is external to this transitional Terraform root and
must be supplied through runtime configuration. Its former ElastiCache broker resource has been
removed from code; existing Terraform state and Redis data must be drained and inspected before
any apply that could destroy that resource. The configuration exists, but no live deployment is
claimed. CI runs format and backend-free validation; releases do not deploy it and no ordinary
workflow applies Terraform.

Terraform apply is an operator-controlled infrastructure lifecycle. Review an account-specific
plan, cost, IAM trust, network rules, state, and data-volume consequences, then approve and apply
the saved plan separately. The host initializer selects EBS by configured volume ID and refuses to
format a blank volume unless explicitly invoked with `--initialize-empty-volume`; verify the
attached volume ID and recoverable backups before initialization. Do not apply a plan from CI or an
application release.

Sources: [platform deployment assets](../../deployment/) · [Terraform workflow](../../.github/workflows/ci.yml) · [release workflow](../../.github/workflows/release.yml)
