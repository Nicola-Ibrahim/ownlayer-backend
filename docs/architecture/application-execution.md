# Application execution

## Command execution

Authorization happens at the Facade before Mediator execution. Public Identity operations and
fixed trusted internal actions use their own Facade paths.

```mermaid
sequenceDiagram
    participant F as Facade
    participant C as ACTION
    participant M as Mediator
    participant H as Handler
    participant R as Domain/repo
    participant DB as DB
    F->>C: Open action scope
    F->>M: Execute authorized command
    M->>H: Invoke handler
    H->>R: Apply domain behavior
    R->>DB: Persist aggregate state
    opt Durable asynchronous work required
        R->>DB: Persist outbox message in same transaction
    end
    H-->>F: Typed result
    F->>DB: Commit or roll back through Unit of Work
    F->>C: Close ACTION scope
```

Handlers orchestrate domain objects and repositories persist them. The Facade owns OPA policy
evaluation and transaction completion; project membership mutations additionally check the actor's
current role under the project lock. Modules only register dependencies. Handlers and repositories
do not receive a Unit of Work or session.

## Query execution

```mermaid
sequenceDiagram
    participant F as Facade
    participant C as ACTION
    participant M as Mediator
    participant H as Query handler
    participant DB as DB
    F->>C: Open action scope
    F->>M: Execute authorized query
    M->>H: Invoke query handler
    H->>DB: Read scoped projection
    H-->>F: Typed result
    F->>DB: Complete Unit of Work
    F->>C: Close ACTION scope
```

## Dependency scopes

```mermaid
flowchart TB
    APP["APP: settings, engine, OPA client"] --> REQUEST["REQUEST: HTTP credentials and Facades"]
    REQUEST --> IDACTION["ACTION: Identity authentication"]
    REQUEST --> HUBACTION["ACTION: Hub operation"]
    IDACTION --> DB1[("Session A")]
    HUBACTION --> DB2[("Session B")]
    classDef lifetime fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    classDef transaction fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class APP,REQUEST lifetime
    class IDACTION,HUBACTION,DB1,DB2 transaction
```

Each action scope gets one SQLAlchemy session shared by its repositories, trusted-facts reader, and
Unit of Work. Hub calls Identity's public authentication contract before opening Hub's action; the
two actions have independent transactions. Worker and relay operations use separate short database
transactions.

## Multi-phase credential workflows

```mermaid
sequenceDiagram
    participant F as IdentityFacade
    participant A as ACTION
    participant U as User/session repo
    participant P as Password adapter
    participant DB as DB
    F->>A: Read account and security version
    A->>U: Load account state
    U->>DB: Short read / lock
    A-->>F: Close phase
    F->>P: Verify or hash outside transaction
    F->>A: Open fresh ACTION
    A->>U: Re-read and revalidate account version
    U->>DB: Persist credential, throttling, and session outcome
    A-->>F: Commit
```

Login, password change, and password setup keep expensive password work outside database
transactions, then revalidate credentials before persistence. Rejected logins still commit the
required throttling and lockout state. See the [Identity application](../../src/identity/application/)
and [Identity Facade](../../src/identity/infra/facade.py).

Account deactivation is a deliberate cross-context exception: one ACTION session locks the Identity
account before Hub locks its project scope in stable project-ID order. It refuses to deactivate an
account that would leave a project without an active administrator; otherwise account state,
membership demotions, session revocation, and password-setup invalidation commit together.

## External provider calls

Authorize and load scoped credentials in a short action; close it before GitHub, SSH, Docker, or
AWS calls. When provider results change local state, open another action, revalidate permission,
and persist the result. The existing Hub Facade authorization path revalidates the session and OPA
decision inside the persistence action, before its protected writes. Access methods group related
reads and commit related writes through one Unit of Work. Provider effects already started cannot be
rolled back by a later revocation; existing retry and reconciliation behavior handles operations
whose local persistence fails. Durable asynchronous operations use the
[transactional outbox](asynchronous-processing.md).

Sources: [API composition](../../src/api/composition.py) · [Hub Facade](../../src/hub/infra/facade.py) · [Identity Facade](../../src/identity/infra/facade.py) · [Unit of Work](../../src/shared/db/unit_of_work.py)
