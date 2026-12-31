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
default application worker and local Docker worker are mutually exclusive; the supported
`--local-docker` startup scales the default `worker` service to zero and mounts the host Docker
socket only into the alternative worker. Relay and each scheduler are independent containers using
the shared Worker image. PostgreSQL and RabbitMQ are local containers with persistent volumes.
See the [local runbook](../runbooks/local-development.md).

## Proposed AWS-native runtime

```mermaid
flowchart LR
    Frontend["External frontend"] -->|HTTPS| Ingress
    subgraph AWS["Proposed Ownlayer AWS account — not provisioned"]
        subgraph Public["Public entry point"]
            Ingress["Managed ingress / API endpoint"]
        end
        subgraph Private["Private service network"]
            API["API: authenticated requests, credential registration/encryption, and enabled connection verification"] --> OPA["OPA: policy evaluation configuration"]
            API --> DB[("Managed PostgreSQL")]
            CommandRelay["API command relay: Backend DB + command permissions"] --> DB
            CommandRelay --> RabbitMQ[("Managed RabbitMQ command exchange")]
            ResultRelay["Worker result relay: Worker DB + result permissions"] --> WorkerDB[("Worker PostgreSQL")]
            ResultRelay --> ResultExchange[("Managed RabbitMQ result exchange")]
            ResultExchange --> ResultConsumer["Backend result consumer"] --> DB
            General["Application worker pool: enabled application/resource provider configuration"] --> DB
            Infra["Provisioning worker pool: approved customer infrastructure credentials"] --> DB
            RabbitMQ --> General
            RabbitMQ --> Infra
            AppScheduler["Application scheduler: broker settings"] --> RabbitMQ
            InfraScheduler["Provisioning scheduler: broker settings"] --> RabbitMQ
            DB -.->|Protected backups| Storage["Object storage"]
        end
        Ingress --> API
    end
    API --> GitHub["GitHub API / App"]
    General --> GitHub
    API -->|Verify registered role and bucket when enabled| Customer
    General -->|Enabled customer resource-provider operations| Customer
    Infra -->|Customer-approved operations| Customer["Customer VPS / AWS"]
```

This is a target separation of processes and trust boundaries, not an implemented AWS deployment.
Runtime network placement, IAM roles, managed service settings, storage use, task definitions, and
deployment automation still require a separately reviewed design and implementation. The API gets
only settings for authenticated requests, encrypting registered server credentials, and enabled
connection checks. The application worker gets settings and permissions for its enabled application
and resource providers, including the customer-server credential encryption key used to transfer
approved SSH keys into GitHub deployment secrets. The provisioning worker gets customer
infrastructure credentials needed by approved VPS and Terraform operations. Relay settings cover
PostgreSQL and broker publication;
schedulers use their broker settings, with scheduled handlers obtaining their own required runtime
dependencies. OPA receives policy-evaluation configuration. These are responsibility boundaries,
not specified AWS IAM policies or network rules. The configured Doppler project keeps the `dev`,
`stg`, and `prd` environment configurations. Doppler runs on the developer host for local `dev`
Compose only. AWS runtime secret injection is not implemented by these deployment assets; the
future AWS runtime must inject each process's required configuration independently.

| Image | Process roles | Runtime configuration boundary |
| --- | --- | --- |
| API | FastAPI | API settings and backend settings required by API capabilities |
| Worker | Application and provisioning workers, relay, schedulers | Per-process settings; worker credentials stay out of relay and scheduler |
| OPA | Policy service | Versioned policy bundle in the image |

The runtime pulls environment-independent images from the container registry. Local Compose
forwards explicitly mapped variables from host Doppler. Future AWS runtime configuration must be
injected independently of image builds; no container-side Doppler integration is used.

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
