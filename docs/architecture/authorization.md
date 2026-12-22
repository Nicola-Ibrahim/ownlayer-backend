# Authentication and Authorization

[Architecture index](../README.md)

HTTP accepts browser session cookies only. Identity validates the JWT signature and expiry, then validates the server-side session, account status, security version, expiration, and CSRF token when a request changes state. The browser cookie is HttpOnly, Secure in production, and SameSite Lax. Personal API tokens and bearer-token API authentication are removed.

## Request authorization flow

```mermaid
sequenceDiagram
    participant API as FastAPI
    participant H as HubFacade
    participant I as IdentityFacade
    participant DB as PostgreSQL
    participant F as Hub facts reader
    participant O as OPA
    participant M as Mediator
    participant U as Unit of Work
    API->>H: Typed command or query + browser credentials
    H->>I: Authenticate session and CSRF when required
    I->>DB: Verify JWT-backed database session
    I-->>H: AuthenticatedPrincipal(user_id, session_id)
    H->>U: Open ACTION transaction
    H->>F: Read current membership, repository, ownership and target facts
    F->>DB: Scoped reads and required locks
    H->>O: Evaluate declared business action and trusted facts
    alt Allowed
        O-->>H: Allow
        H->>M: Dispatch authorized message
        M-->>H: Result value
        H->>U: Commit
        H-->>API: Result.ok
    else Denied or OPA unavailable
        O-->>H: Deny or error
        H->>U: Roll back
        H-->>API: Result.fail
    end
```

OPA is the single application permission decision point. The Module boundary is the enforcement point. Authorization facts come from PostgreSQL through the Hub persistence adapter in the same ACTION session as repositories. The request includes only authenticated user identity, the message's stable action, and the facts required for that operation. It never includes credentials or complete command payloads. Missing membership and permission are explicit facts; OPA denies by default. OPA failures and malformed decisions fail closed.

HTTP composition keeps public authentication, protected Identity and Hub operations, signed GitHub webhooks, and operational health routes in separate router groups. The protected Hub router applies browser credential and CSRF/origin processing at the group boundary. GitHub webhooks bypass browser-session requirements only after HMAC signature, event, payload, and delivery-ID validation. They receive the narrow `GitHubWebhookProcessor` contract, which can enqueue only the pull-request-close cleanup command; the user-facing `HubFacade` contract does not expose generic internal command execution. OPA still evaluates that fixed command as the trusted system subject.

Hub resolves the project's organization and active organization membership from persisted rows before evaluating a project action. It also resolves the user's project role independently. Organization membership is required for current access but does not imply project membership or repository permission. Project listings join active organization membership and project membership. Organization creation assigns its creator as owner in the same transaction; project creation assigns the creator as project admin in the same transaction. OPA requires an active organization and owner/admin role to create a project or issue an organization invitation. Invitation acceptance is authorized only for the user ID persisted on that invitation.

Onboarding progress and blueprint catalog reads require active project membership; selecting a blueprint requires project admin. The selection handler also reloads the project, connected service repository, persistent development and production environments, and both verified organization-owned servers within the dispatch transaction before saving the versioned selection.

Beta admission is separate from customer organization invitations. A trusted operator issues a seven-day beta invitation through `IdentityFacade.execute_internal(IssueBetaInvitationCommand)` and delivers its one-time secret out of band. The public `POST /api/v1/auth/beta-invitations/accept` endpoint redeems it while setting the initial password. Public registration remains unavailable.

## Trusted authorization facts

```mermaid
flowchart LR
    Cookie["HttpOnly session cookie"] --> Identity["IdentityFacade"]
    Identity -->|User and session IDs| Hub["HubFacade"]
    Hub --> Facts["ACTION-scoped PostgreSQL facts reader"]
    Facts -->|Membership / project role| DB[("PostgreSQL")]
    Facts -->|Repository role / target / owner| DB
    Hub -->|Subject + action + resource| OPA["OPA / Rego"]
    OPA -->|Allow or deny| Hub
    Hub -->|Allowed operation| Mediator
```

Project roles are `admin` and `developer`. Repository roles are `editor` and `viewer`. Project administrators can manage connected repositories. Developers need an explicit repository role for repository-level delivery access; repository viewers can read, and editors can read and write. Resource operations are constrained by project membership, current ownership, and administrator role. Database queries remain project scoped even after an OPA allow.

Identity self-service actions use the authenticated user as the subject and resource owner. Login and password setup completion are public use cases. Browser-session validation is a security operation at `IdentityFacade.authenticate()`, not a CQRS query. CSRF recovery uses the cookie-backed session plus validated origin and OPA ownership checks. Internal account operations use the trusted Facade entry point; browser dispatch rejects internal messages. OPA authorizes those internal actions using the fixed system identity. See [Identity use cases](identity-use-cases.md) for the full input, dependency, result, and authorization inventory.

Sources: [HubFacade](../../src/hub/infra/facade.py) · [IdentityFacade contract](../../src/identity/contracts.py) · [Facts reader](../../src/hub/infra/persistence/authorization_facts.py) · [Policies](../../policies/)
