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
    REQUEST --> RESOLVE["IdentityFacade: verify signed principal"]
    RESOLVE --> HUBACTION["ACTION: Hub session validation, OPA and operation"]
    RESOLVE -. "legacy token lookup only" .-> IDACTION
    REQUEST --> IDACTION["ACTION: Identity API operation or legacy lookup"]
    IDACTION --> DB1
    HUBACTION --> DB2[("Session B")]
    classDef lifetime fill:#172b42,stroke:#60a5fa,color:#f1f5f9
    classDef transaction fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class APP,REQUEST lifetime
    class IDACTION,HUBACTION,DB1,DB2 transaction
```

Each action scope gets one SQLAlchemy session shared by its repositories, trusted-facts reader, and
Unit of Work. Hub resolves signed token identity through Identity, then validates and refreshes the
session, checks CSRF and OPA, and executes the protected operation in one Hub ACTION. Legacy tokens
without a session claim use a short Identity lookup before that ACTION. Identity API operations
validate and refresh their session in their own ACTION. Worker and relay operations use separate
short database transactions.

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
and persist the result. The shared Hub protection check validates and refreshes the session and
evaluates OPA inside that persistence action. Access adapters invoke the check directly and do not
depend on HubFacade. Related reads share an action, as do related writes. Provider effects already
started cannot be rolled back by a later revocation; existing retry and reconciliation behavior
handles operations whose local persistence fails. Durable asynchronous operations use the
[transactional outbox](asynchronous-processing.md).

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
        H->>X: Persist result
        X->>A: Revalidate session and OPA, then persist
    end
    H-->>F: Typed result
```

Ordinary operations use one authorized ACTION and UnitOfWork. Only registrations marked
`external_io` use the provider-spanning path above; their handler scope has no UnitOfWork, and
access adapters open short actions for trusted reads and protected persistence.

## GitHub and hosting execution classification

GitHub reads that the caller needs immediately stay synchronous. Their Hub handlers first load a
trusted installation/repository snapshot through an access port, which commits its short ACTION,
then call GitHub and return the typed result. This includes `ListAvailableRepositoriesHandler`,
`ListBranchesHandler`, `ListPullRequestsHandler`, `GetPullRequestHandler`,
`ListWorkflowsHandler`, `ListWorkflowRunsHandler`, `GetWorkflowRunHandler`,
`GetWorkflowLogsHandler`, `ListProviderDeploymentsHandler`, `GetProviderDeploymentHandler`,
`GetConfigurationPullRequestStatusHandler`, and `ResolveSourceRevisionHandler`. These reads do not
create operation records or outbox messages.

`CompleteGitHubConnectionHandler`, `VerifyGitHubInstallationHandler`, `ConnectRepositoryHandler`,
and `ConnectAwsAccountHandler` remain interactive authorization/verification. `RequestPreviewEnvironmentHandler`
and `AcceptMergedConfigurationHandler` also remain synchronous because each needs a provider result
before its next domain transition; persistence uses a fresh authorized ACTION.
Preview acceptance already writes the preview, immutable build request, optional resource request,
and their outbox messages atomically after the immediate pull-request check.

Source import review is local archive inspection. It verifies the connector, then inspects and
reads the archive with `asyncio.to_thread()`; it does not call GitHub or schedule a message.

These durable mutation candidates remain synchronous until their lifecycle and HTTP contracts can
represent an accepted operation and its terminal outcome: `ProposeHostingConfigurationHandler`,
`ConfigureDeploymentEnvironmentsHandler`, `DisconnectDeliveryHandler`, `PublishSourceImportHandler`,
and `CreatePrivateRepositoryHandler`.

| Mutation | Missing durable state or API contract |
| --- | --- |
| `ProposeHostingConfigurationHandler` | Onboarding records the pull request only after GitHub creates it. There is no publishing state or operation identity, while the current response requires the pull-request number, URL, branch, and head commit. |
| `ConfigureDeploymentEnvironmentsHandler` | `DELIVERY_CONFIGURING` exists, but reviewer IDs are not persisted and there is no failed outcome. The current result has no pending/failed status. |
| `DisconnectDeliveryHandler` | `DELIVERY_DISCONNECTING` exists, but no failed outcome is recorded. The current response reports `delivery_connected=false` only after secret deletion succeeds. |
| `PublishSourceImportHandler` | No source-import operation is persisted, and the uploaded archive exists only in the request. The current `201` response contains the created repository identity. |
| `CreatePrivateRepositoryHandler` | No pending repository lifecycle exists. The current `201` response contains the provider repository identity. |

Moving these mutations requires a domain-specific pending/failure record and an HTTP `202` result
with an existing status path or a coordinated status endpoint. The repository has no frontend
client to update, so those response changes are not enabled here. Preserve the current synchronous
contracts until that cutover is coordinated; do not enqueue these mutations without durable input
and user-visible outcome state.

Sources: [API composition](../../src/api/composition.py) · [Hub Facade](../../src/hub/infra/facade.py) · [Identity Facade](../../src/identity/infra/facade.py) · [Unit of Work](../../src/shared/db/unit_of_work.py)
