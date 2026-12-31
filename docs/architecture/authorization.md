# Authorization

## Browser authentication

```mermaid
sequenceDiagram
    participant B as Browser
    participant API as API
    participant I as Identity
    participant DB as PostgreSQL
    B->>API: Session cookie and mutation CSRF
    API->>I: Authenticate
    I->>DB: Validate session and account
    I-->>API: Authenticated principal
    API-->>B: Continue or return authentication error
```

## Hub authorization

```mermaid
sequenceDiagram
    participant H as HubFacade
    participant F as Facts reader
    participant DB as PostgreSQL
    participant O as OPA
    participant M as Mediator
    participant W as Project membership handler
    H->>F: Load trusted facts
    F->>DB: Query scoped facts
    H->>O: Decide business action
    alt Denied or facts missing
        O-->>H: Deny
    else Allowed
        O-->>H: Allow
        H->>M: Dispatch command or query
        opt Project membership mutation
            M->>W: Execute command
            W->>DB: Lock project scope and read current actor role
            W-->>M: Continue or reject stale admin authority
        end
    end
```

The Facade is the policy enforcement point; OPA is the decision point. Both bounded-context
Facades use the shared authorization adapter and resolve their own facts. Handlers and domain
objects do not call OPA.

| Trusted fact | Owner / source |
| --- | --- |
| User, session, account status, credential version, CSRF | Identity and its session/account repositories |
| Organization membership and role | Hub organization persistence |
| Project role and project-to-organization ownership | Hub project and membership persistence |
| Repository permission and repository-to-project relationship | Hub source-control persistence |
| Resource owner, environment, operation, and target existence | Hub resource/infrastructure persistence |
| Connector and credential scope | Hub provider connection persistence |

Missing membership, permission, ownership, or target facts do not grant access. OPA denies by
default; unavailable or malformed decisions fail closed. Scoped SQL queries still enforce project
and organization boundaries after an allow. Project membership changes also recheck the actor's
active administrator role while holding the project lock, so a concurrent role change cannot leave
the command relying on stale OPA facts.

## Access rules

- Organization membership is required but does not grant every project.
- Project roles are `admin` and `developer`; repository roles are `editor` and `viewer`.
- A developer needs an explicit repository permission for repository-scoped operations.
- Mutations require the current session and CSRF validation. Hub revalidates the session before
  commit; already-started external effects cannot be undone by revocation.
- SSE refreshes use the same scoped Get query and repeat authorization.
- GitHub webhooks use size limits, HMAC verification, and delivery-ID deduplication. Only the
  fixed trusted cleanup operation is forwarded for OPA authorization.

Sources: [Hub Facade](../../backend/src/hub/infra/facade.py) · [Identity Facade](../../backend/src/identity/infra/facade.py) · [authorization facts](../../backend/src/hub/infra/persistence/authorization_facts.py) · [policies](../../policies/)
