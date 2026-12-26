# Documentation

[Product](product.md) · [API guide](api.md) · [OpenAPI contract](../tests/contracts/openapi.json) · [Local development](runbooks/local-development.md)

## Architecture

| View | Contents |
| --- | --- |
| [System overview](architecture/system-overview.md) | Context and runtime containers |
| [Bounded contexts](architecture/bounded-contexts.md) | Identity and Hub ownership |
| [Application execution](architecture/application-execution.md) | Facades, Mediator, scopes, and transactions |
| [Authorization](architecture/authorization.md) | Sessions, trusted facts, and OPA |
| [Asynchronous processing](architecture/asynchronous-processing.md) | Outbox, Redis Streams, TaskIQ, workers, and SSE |
| [Data model](architecture/data-model.md) | Selected persistence relationships |

## Infrastructure

| View | Contents |
| --- | --- |
| [Deployment](infrastructure/deployment.md) | Local Compose, transitional EC2, and proposed AWS runtime |
| [Provisioning](infrastructure/provisioning.md) | Customer VPS, Terraform, and delivery boundaries |
| [CI/CD](infrastructure/ci-cd.md) | Validation and immutable image publishing |

## Runbooks

| Runbook | Contents |
| --- | --- |
| [Local development](runbooks/local-development.md) | Doppler, Compose, migrations, and local GitHub setup |
| [Verification](runbooks/verification.md) | Local checks and non-production acceptance |

Diagrams describe implemented paths unless marked **proposed** or **optional**. Source code,
database migrations, infrastructure configuration, and OpenAPI remain authoritative.
