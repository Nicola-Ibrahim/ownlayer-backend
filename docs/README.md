# Architecture Documentation

[Project overview](../README.md)

Ownlayer is a Python modular monolith with Identity and Hub bounded contexts, a shared PostgreSQL control-plane database, and separately running background workers. Customers retain ownership of their source, infrastructure, deployment configuration and data.

| View | Documentation |
| --- | --- |
| Public API route and handler map | [API execution map](api/route-map.md) |
| Removed endpoint migration | [Frontend API migration](api/frontend-migration.md) |
| Domain boundaries | [Bounded contexts](architecture/bounded-contexts.md) |
| Command and query execution | [Application execution](architecture/application-execution.md) |
| Dependency lifetimes | [Dependency injection](architecture/dependency-injection.md) |
| Authentication and policy enforcement | [Authorization](architecture/authorization.md) |
| Atomicity and multi-phase workflows | [Transactions](architecture/transactions.md) |
| Outbox, broker, workers and resource states | [Asynchronous processing](architecture/asynchronous-processing.md) |
| Persistence relationships | [Data model](architecture/data-model.md) |
| Local Compose, target AWS runtime and transitional EC2 | [Deployment](infrastructure/deployment.md) |
| Local Doppler runtime scopes and Service Tokens | [Doppler runtime configuration](infrastructure/doppler-runtime.md) |
| Dedicated GitHub and non-production VPS acceptance | [Live hosting verification](infrastructure/live-hosting-verification.md) |
| Customer-owned Terraform execution | [AWS Terraform stacks](infrastructure/customer-terraform.md) |
| CI and release publishing | [CI/CD](infrastructure/ci-cd.md) |

## Conventions

C4-style views describe static structure; sequence diagrams describe interactions; flowcharts describe process boundaries; state diagrams describe lifecycle transitions; ER diagrams describe selected persistence relationships. Mermaid sources are embedded in Markdown.

The diagrams describe implemented paths unless explicitly identified as a design goal or optional hosting configuration. Source code and migrations remain authoritative.
