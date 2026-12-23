# Deployment architecture

## Lifecycle ownership

| Lifecycle | Configuration | Owner |
| --- | --- | --- |
| Ownlayer platform infrastructure | `deployment/terraform/`, `deployment/ansible/`, monitoring and operations scripts | Platform operators |
| Ownlayer image release | `.github/workflows/release.yml`, API/Worker/OPA Dockerfiles | CI and release workflow |
| Customer infrastructure execution | `src/worker/templates/`, Hub use cases and isolated provisioning workers | Customer-approved Hub operations |

Shared application hosting templates live under [`src/hub/infra/hosting/templates`](../../src/hub/infra/hosting/templates/).
Do not treat customer assets as Ownlayer platform deployment configuration.

## Local Compose

```mermaid
flowchart LR
    Developer --> Doppler
    Doppler --> Compose["Local Compose"]
    Compose --> API["API process"]
    Compose --> Migration["One-shot migration process"]
    Migration --> PG[("Local PostgreSQL")]
    API --> OPA["OPA"]
    API --> PG[("Local PostgreSQL")]
    API --> GitHub["GitHub"]
    Relay["Outbox relay"] -->|Claim committed messages| PG
    Relay --> Redis[("Local Redis Streams")]
    Redis --> Worker["Application worker"]
    Redis --> LocalDocker["Optional local Docker worker"]
    Redis --> Provisioning["Optional provisioning worker"]
    Schedulers["Schedulers"] --> Redis
    Worker --> Providers["Provider adapters"]
    Provisioning --> Customer["Customer VPS / AWS"]
```

`compose.yaml` is for local development and integration testing only. It builds three images: API,
Worker, and OPA. Worker, relay, and schedulers use the same Worker image as independent processes
with role-scoped settings. PostgreSQL and Redis are local containers with persistent volumes.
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
            API["FastAPI runtime"] --> OPA["OPA service"]
            API --> DB[("Managed PostgreSQL")]
            Relay["Outbox relay"] --> DB
            Relay --> Redis[("Managed Redis Streams")]
            General["General worker pool"] --> DB
            Infra["Isolated infrastructure worker pool"] --> DB
            Redis --> General
            Redis --> Infra
            Schedulers["Scheduling processes"] --> Redis
            DB -.->|Protected backups| Storage["Object storage"]
        end
        Ingress --> API
    end
    API --> GitHub["GitHub API / App"]
    General --> GitHub
    Infra -->|Explicit customer authorization| Customer["Customer VPS / AWS"]
```

This is a target separation of processes and trust boundaries, not an implemented AWS deployment.
Runtime network placement, IAM roles, managed service settings, storage use, task definitions, and
deployment automation still require a separately reviewed design and implementation. Keep API,
workers, relay, and schedulers as distinct runtime roles; managed data services stay private; only
the provisioning pool receives customer infrastructure credentials. Doppler remains the runtime
configuration source.

| Image | Process roles | Runtime configuration |
| --- | --- | --- |
| API | FastAPI | API-scoped Doppler config |
| Worker | General and isolated provisioning workers, relay, schedulers | Separate Doppler config per role |
| OPA | Policy service | Versioned policy bundle in the image |

The runtime pulls these images from the container registry. Doppler supplies role-scoped runtime
configuration; the API, worker roles, relay, and schedulers do not share one broad config.

## Transitional EC2 configuration

[`deployment/terraform/aws-platform`](../../deployment/terraform/aws-platform/) retains a
single-host EC2 configuration with encrypted EBS, ECR, S3 state bootstrap and backup resources, IAM/OIDC, and
optional private RDS/Redis. It is legacy/transitional, not the AWS-native target. The configuration
exists, but no live deployment is claimed. CI runs format and backend-free validation; releases do
not deploy it and no ordinary workflow applies Terraform.

Terraform apply is an operator-controlled infrastructure lifecycle. Review an account-specific
plan, cost, IAM trust, network rules, state, and data-volume consequences, then approve and apply
the saved plan separately. The host initializer selects EBS by configured volume ID and refuses to
format a blank volume unless explicitly invoked with `--initialize-empty-volume`; verify the
attached volume ID and recoverable backups before initialization. Do not apply a plan from CI or an
application release.

Sources: [platform deployment assets](../../deployment/) · [Terraform workflow](../../.github/workflows/ci.yml) · [release workflow](../../.github/workflows/release.yml)
