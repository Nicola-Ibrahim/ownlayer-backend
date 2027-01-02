# Application execution

## Command execution

Authorization happens at the Facade before Mediator execution. Facades expose `execute()` for
commands and `query()` for reads. Public Identity operations and fixed trusted internal actions use
their own Facade paths.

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
    F->>M: Dispatch authorized query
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
    REQUEST --> RESOLVE["API: verify signed principal"]
    RESOLVE --> HUBACTION["ACTION: Hub session validation, OPA and operation"]
    RESOLVE -. "legacy token lookup only" .-> IDACTION
    REQUEST --> IDACTION["ACTION: Identity API operation or legacy lookup"]
    IDACTION --> DB[("One PostgreSQL database")]
    HUBACTION --> DB
    classDef lifetime fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    classDef transaction fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class APP,REQUEST lifetime
    class IDACTION,HUBACTION,DB transaction
```

Each action scope gets one SQLAlchemy session shared by its repositories, trusted-facts reader, and
Unit of Work. The API verifies signed session claims and passes the principal in request credentials.
Hub then revalidates and refreshes the session with Identity's session-validation implementation in
the same Hub ACTION, checks CSRF and OPA, and dispatches the protected operation. It does not call
the Identity Facade for each normal signed-session request. Legacy signed tokens with opaque session
claims use a short Identity Facade query to resolve their persisted session before the Hub ACTION.
Identity API operations validate and refresh their session in their own ACTION. Worker and relay
operations use separate short database transactions.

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
required throttling and lockout state. See the [Identity application](../../backend/src/identity/application/)
and [Identity Facade](../../backend/src/identity/infra/facade.py).

Account deactivation is a deliberate cross-context exception: one ACTION session locks the Identity
account before Hub locks its project scope in stable project-ID order. It refuses to deactivate an
account that would leave a project without an active administrator; otherwise account state,
membership demotions, session revocation, and password-setup invalidation commit together.

## External provider calls

Durable provider mutations are accepted with an outbox message and run by Worker. Immediate
provider reads remain synchronous. The bounded GitHub and AWS reads use strict provider timeouts
and a total Hub operation deadline. They can remain inside the normal UnitOfWork when the operation
needs the provider result before making its atomic local decision. These requests do not provision
infrastructure, retry with application backoff, or take an unnecessary database lock. Long-running
external mutations remain Worker jobs.

GitHub connection verification uses a separate staged boundary. The Facade authorizes and commits
one short ACTION before execution. `VerifyGitHubInstallationHandler` and
`CompleteGitHubConnectionHandler` then call the provider between short state transitions through
`ActionGitHubAuthorizationAccess`; their handler scope does not own a UnitOfWork. Each transition
reloads the attempt and checks its principal, session binding, status, and state digest before
writing, which prevents stale and replayed callbacks. Removing this access adapter would either
hold a transaction across GitHub or lose those attempt-state transition boundaries.

```mermaid
sequenceDiagram
    participant F as HubFacade
    participant A as ACTION / UnitOfWork
    participant M as Mediator
    participant H as Handler
    participant X as Access adapter
    participant P as Provider
    F->>A: Validate session, refresh, evaluate OPA
    A-->>F: Commit authorization action
    F->>M: Execute authorized message without UnitOfWork
    M->>H: Resolve handler in ACTION scope
    H->>X: Load trusted provider context
    X->>A: Read repositories and commit short action
    H->>P: Make provider request outside transaction
    opt Provider result changes protected state
        H->>X: Re-read attempt and persist result
        X->>A: Check principal binding, status, and digest; commit
    end
    H-->>F: Typed result
```

Ordinary operations use one authorized ACTION and UnitOfWork. Only the two GitHub connection
handlers are marked `external_io`; their handler scope has no UnitOfWork and the access adapter
opens short actions for each protected state transition.

## GitHub and hosting execution classification

GitHub reads that the caller needs immediately stay synchronous and do not create operation
records or outbox messages. Their provider requests use bounded client timeouts and the Facade's
total operation deadline. This includes `ListAvailableRepositoriesHandler`, `ListBranchesHandler`,
`ListPullRequestsHandler`, `GetPullRequestHandler`, `ListWorkflowsHandler`,
`ListWorkflowRunsHandler`, `GetWorkflowRunHandler`, `GetWorkflowLogsHandler`,
`ListProviderDeploymentsHandler`, `GetProviderDeploymentHandler`,
`GetConfigurationPullRequestStatusHandler`, and `ResolveSourceRevisionHandler`.

`CompleteGitHubConnectionHandler`, `VerifyGitHubInstallationHandler`, `ConnectRepositoryHandler`,
and `ConnectAwsAccountHandler` remain interactive authorization/verification. `RequestPreviewEnvironmentHandler`
and `AcceptMergedConfigurationHandler` also remain synchronous because each needs a provider result
before its next domain transition; persistence uses a fresh authorized ACTION.
Preview acceptance already writes the preview, immutable build request, optional resource request,
and their outbox messages atomically after the immediate pull-request check.

Source import review is local archive inspection. Publication re-inspects the uploaded archive in
the authorized Hub request, persists the validated bytes in a dedicated bounded archive table, and
commits the source-import record and outbox message atomically. The Worker reads the staged archive;
it never depends on request memory or browser credentials.

Durable provider mutations are accepted by Hub and executed by application Worker handlers:

| Mutation | Accepted state and Worker outcome |
| --- | --- |
| `ProposeHostingConfigurationHandler` | `configuration_publishing` is persisted with the onboarding revision. Worker creates or reconciles the pull request and records its number, URL, branch, and head commit, or moves onboarding to `configuration_publication_failed`. |
| `ConfigureDeploymentEnvironmentsHandler` | `delivery_configuring` persists production reviewer IDs. Worker configures both environments and records `delivery_configured`, or records `delivery_configuration_failed`. |
| `DisconnectDeliveryHandler` | `delivery_disconnecting` remains pending until Worker removes managed secrets. Success returns onboarding to `configuration_accepted`; permanent errors become `delivery_disconnection_failed`. |
| `CreatePrivateRepositoryHandler` | A capability-specific creation record stores the request and trusted GitHub connection snapshot. Worker creates or reconciles the private repository and records its actual identity or failure. |
| `PublishSourceImportHandler` | A capability-specific import record and separately stored archive are committed with the outbox message. Worker publishes the reviewed files, records the repository identity or failure, then removes staged archive bytes. |

These commands return `202 Accepted`; each status query is project-scoped and authorizes the caller
at the Hub facade boundary. Authorization is checked when the operation is accepted. A later
membership or role revocation does not cancel already accepted work; there is no cancellation API.
Workers revalidate the persisted connector identity and installation before provider execution, so
disconnecting or replacing the GitHub connector stops stale pending work. Only the durable requester
ID and provider identity snapshot are persisted; browser session and CSRF credentials are never
included in operation rows or outbox payloads.

The repository has no frontend client. Before deployment, clients must treat proposal, delivery
configuration, and delivery disconnection responses as pending onboarding stages and poll the
returned `/projects/{project_id}/onboarding` resource. Private repository creation returns a
backend-generated `creation_id` and a `Location` for
`/projects/{project_id}/repository-creations/{creation_id}`; source import returns a backend-
generated `import_id` and a `Location` for
`/projects/{project_id}/source-imports/{import_id}`. Those operation resources expose `pending`,
`succeeded`, and `failed`; provider details are available only after success. Source import no
longer accepts a client-generated `import_id`.

Sources: [API composition](../../backend/src/api/composition.py) · [Hub Facade](../../backend/src/hub/infra/facade.py) · [Identity Facade](../../backend/src/identity/infra/facade.py) · [Unit of Work](../../backend/src/backend_core/db/unit_of_work.py)
