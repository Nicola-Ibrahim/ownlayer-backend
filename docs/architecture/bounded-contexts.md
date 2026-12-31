# Bounded contexts

Identity and Hub are business boundaries within one modular monolith. They share PostgreSQL but
own separate domain, application, and persistence code.

```mermaid
flowchart LR
    HTTP["FastAPI"] --> IdentityFacade["IdentityFacade"]
    HTTP --> HubFacade["HubFacade"]
    HubFacade -->|Public authentication contract| IdentityFacade
    IdentityFacade --> Identity["Identity"]
    HubFacade --> Hub["Hub"]
    Identity --> DB[("Shared PostgreSQL")]
    Hub --> DB
    IdentityFacade --> OPA["Shared OPA adapter"]
    HubFacade --> OPA
    classDef boundary fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    class Identity,Hub boundary
```

| Context | Owns | Entry point |
| --- | --- | --- |
| Identity | Accounts, password credentials, login throttling, browser sessions, CSRF, and beta admission | `IdentityFacade` |
| Hub | Organizations, organization invitations, projects, project membership, GitHub connectors and repositories, services, environments, delivery, resources, and customer infrastructure | `HubFacade` |

Hub authenticates browser users through Identity's public facade and receives a minimal principal.
It resolves its own organization, project, repository, ownership, and resource facts. Identity does
not own project membership or resource permissions.

## Dependency rules

- HTTP routes call a bounded-context Facade; the Mediator dispatches typed commands and queries.
- Identity and Hub each apply OPA decisions at their Facade boundary through the shared adapter.
- Domain code does not depend on OPA, HTTP, SQLAlchemy, or provider clients.
- Application handlers coordinate domain behavior and persistence; infrastructure adapters implement
  repository and provider contracts.
- Shared code contains technical primitives such as database, authorization transport, and outbox;
  it does not own customer business rules.

Source roots: [`backend/src/identity`](../../backend/src/identity/) · [`backend/src/hub`](../../backend/src/hub/) · [shared](../../packages/shared/src/shared/)
