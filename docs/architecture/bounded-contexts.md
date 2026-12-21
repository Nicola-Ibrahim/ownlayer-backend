# Bounded Contexts

[Architecture index](../README.md)

Identity and Hub are logical bounded contexts in one API application and share the control-plane database.

## Context map

```mermaid
flowchart TB
    API["FastAPI endpoints"]
    subgraph Identity["Identity bounded context"]
        IF["IdentityFacade"]
        Accounts["Accounts and credentials"]
        Auth["Login and browser sessions"]
        Profile["Profile"]
        IF --> Accounts
        IF --> Auth
        IF --> Profile
    end
    subgraph Hub["Hub bounded context"]
        HF["HubFacade"]
        Projects["Projects"]
        SourceControl["GitHub connections, repositories and source preparation"]
        Delivery["Builds, managed deployments and external delivery status"]
        Environments["Environment instances and previews"]
        Resources["Resource management"]
        Infrastructure["Customer infrastructure"]
        HF --> Projects
        HF --> SourceControl
        HF --> Delivery
        HF --> Environments
        HF --> Resources
        HF --> Infrastructure
    end
    API --> IF
    API --> HF
    HF -->|"IdentityFacade contract: validate browser session"| IF
    HF -->|"trusted facts and stable action"| OPA["OPA policy decision point"]
```

Hub uses Identity's public `IdentityFacade` contract to authenticate browser requests. Identity returns only the authenticated user and session identifiers. Hub reads project membership, repository access, ownership, and resource state from trusted database records inside the ACTION scope, then asks OPA before dispatching a protected operation.

| Area | Responsibility |
| --- | --- |
| Accounts | User lifecycle and credentials |
| Authentication | Password verification and browser session creation |
| Sessions | Browser session lifecycle and CSRF validation |
| Profile | User profile |
| Projects | Project metadata, environments and membership |
| Source control | GitHub App connections, repositories, repository access and source preparation |
| Delivery | Immutable source revisions, Hub-managed image builds and deployments, and externally managed CI/CD workflow/deployment monitoring |
| Environments | Environment definitions and instances, preview lifecycle, dependency readiness, lifetime and coordinated cleanup |
| Resource management | Temporary database and virtual-machine resources, quotas, leases and durable operations |
| Infrastructure | Organization-owned customer VPS registration, SSH identity verification, inspection and management disconnection |

There is no personal API token subsystem. Browser authentication uses a signed session cookie backed by a server-side session row. GitHub App installation references and resource connection secrets are stored as scoped provider data, not user bearer tokens. Disconnecting a GitHub connection clears its active installation reference while retaining the verified stable account identity and repository identities needed for reconnection and delivery history. Reauthorizing the same GitHub account reactivates that connection.

GitHub is connected only through the official GitHub App installation and user authorization flow. Ownlayer stores verified account and installation identifiers, mints short-lived installation tokens in the infrastructure adapter, and never persists temporary user authorization tokens. Installation-scoped repository discovery is limited to repositories granted to that installation. Project administrators can connect an existing repository or request a private repository under the connected GitHub account; exact account/name lookup lets a retry recover a repository created before a lost response, and public repositories are never made private automatically. GitHub enforces the App's repository-creation permission. Persistent connection records contain no credential ciphertext or key IDs.

Customer project creation initializes durable project onboarding in the same transaction. Project members can read its progress and the versioned blueprint catalog; project administrators can select the current `fastapi-vps-postgresql` version `1.2.0` after registering a connected service. Previously persisted onboarding selections on versions `1.0.0` and `1.1.0` remain readable and render their matching versioned templates. New 1.2.0 configuration uses Ownlayer workflow and branch names. VPS runtime paths and the SSH deployment account retain their established `developers-hub` identifiers because the shared Ansible setup provisions those paths and account. Versions 1.0.0 and 1.1.0 retain their historical generated names. The service must use a connected repository; onboarding also requires persistent `development` and `production` environments and two different verified VPS targets owned by the project's organization. The accepted parameters include those resource identities and distinct DNS hostnames. Database constraints bind the selected service and environments to the project and both servers to its organization. The versioned renderer in `hub.infra.hosting` produces deterministic Compose, Caddy, GitHub Actions, backup/restore scripts, `.env.example`, and `hub.yaml` files without embedding credentials. `POST /projects/{project_id}/onboarding/configuration` publishes these files to a dedicated GitHub branch and opens a pull request. Existing generated paths are changed only in that branch, so the proposed additions and replacements remain subject to customer review and merge; Hub never writes them to the default branch. The GitHub adapter verifies existing retry branch content before reusing it. The onboarding aggregate persists the pull request identity and exact head SHA with optimistic revisions. Project members can read live PR status through `GET /projects/{project_id}/onboarding/configuration`; the provider adapter counts each reviewer's latest approval only when it applies to the current PR head and reports merge state. A project administrator advances onboarding with `POST /projects/{project_id}/onboarding/configuration/accept`, which rechecks current-head approval and merge state through GitHub before recording the accepted immutable head SHA. Hub never merges the PR. `GET /projects/{project_id}/onboarding` also reports the latest durable server-configuration operation for each selected VPS. Project administrators can start those existing bounded Ansible operations through the organization-scoped server configuration API. Project service builds dispatch the generated customer GitHub Actions workflow, persist the external run reference, and reconcile the exact source SHA, configuration digest, workflow run, and immutable image digest into the Build aggregate. Persistent deployment requests dispatch the generated customer workflow for the assigned development or production VPS; production uses the configured GitHub environment reviewers. The workflow deploys the same immutable digest, verifies the pinned SSH host key and HTTPS health endpoint, and reports a correlated terminal result. Hub records the verified Deployment and updates the service's active release only after successful observation. Customer GitHub Actions deployments have no operator-managed `target_id`; Hub-managed deployments retain their target identity. A health-verified deployment to the configured production environment also records the first onboarding completion timestamp and deployment ID atomically with the deployment and active-release update; later deployments remain available. This initial complete hosting blueprint targets one FastAPI service per project journey. These provider paths have unit and fake-provider coverage; no live GitHub or customer VPS acceptance has been run.

Project administrators can submit a ZIP for source-import review through the connector-scoped API. Hub streams a maximum 50 MB request, validates archive entries without extracting or executing them, and returns file hashes plus filename-based warnings for likely credentials, database dumps, local development artifacts, and GitHub Actions workflows. OPA authorizes the connector before inspection, and archive inspection runs after the short authorization transaction closes. The review explicitly says filename checks are incomplete and warns that acknowledging a GitHub Actions workflow may allow it to run after repository creation. Publishing requires the customer to upload the same archive again and provide the review ID and digest, exclude paths, and acknowledge warnings. Hub creates a private repository and writes one Git commit through GitHub's Git database API; `.git` metadata is always excluded, and import IDs plus a marker commit make retries recoverable. The source archive is held in memory only for the request and is not retained or executed by Hub. Workflow files remain excluded or require explicit warning acknowledgement because publishing source can activate provider-side automation. GitHub App installations must have repository creation and content write permissions; provider permissions remain the final authority. Repository creation uses GitHub's authenticated-user endpoint, which GitHub lists as available to installation access tokens ([GitHub REST endpoint documentation](https://docs.github.com/en/rest/authentication/endpoints-available-for-github-app-installation-access-tokens)).

Customer VPS management is organization-scoped. The API accepts a customer-provided SSH public host-key fingerprint and a dedicated non-root management key, stores it encrypted and bound to the server and organization IDs, and returns no credential data. Verification resolves the registered hostname, rejects non-public addresses, pins the selected public IP, checks the supplied SSH host-key fingerprint before authentication, and runs a fixed read-only Linux inspection command. A separate durable configuration action runs the version-controlled Ansible playbook only after successful verification; it pins SSH host identity, uses bounded retries and fenced worker claims, and keeps external execution outside database transactions. The playbook rejects unrelated listeners and existing reverse proxies before it configures UFW, Docker Engine, Compose, application storage, and a separate deployment SSH identity. That identity controls only its rootless Docker daemon and does not receive the management SSH key or rootful Docker-group access. Its user-level SSH shell can still control its own containers and files. Earlier rootful runtime markers are rejected for manual, data-preserving migration. Disconnecting management clears both encrypted keys and inspection details while retaining the server record. Configure the paired `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY` and `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID` through Doppler or the deployment runtime to enable registration. Customer deployment, development/production promotion, generated Caddy HTTPS, health observation, and scheduled local backup with manual restore procedures are implemented. Off-site backup transfer, encryption, retention, alerting, and restore rehearsal remain customer-managed; provider and VPS execution have not been verified against live customer infrastructure.

Repository delivery reads include branch heads, pull requests, and individual pull request details. `GET /projects/{project_id}/repositories/{repository_id}/source-inspection?ref=...` resolves a branch, tag, or commit to an immutable SHA, downloads the bounded archive through a short-lived installation token, and returns a summary of application type, Dockerfiles, manifests, workflows, deployment files, and safety warnings under the `delivery.source_archives.get` OPA action. The archive validator and inspector reject traversal, non-regular files, and oversized input; source contents are not returned or executed. This read-only inspection endpoint is intentionally stateless. Hosting onboarding uses the separate durable `POST /projects/{project_id}/repositories/{repository_id}/source-preparations` operation, whose resolved commit and bounded inspection result can be read by preparation ID after a reload. Hub-managed builds have request, retry, cancellation, progress, durable worker, isolated builder, and immutable registry artifact paths. The separately exposed provider-deployment read APIs return GitHub deployment records under the explicit `delivery.provider_deployments.*` authorization actions; their adapter accepts only the versioned `developers_hub` metadata fields (operation ID, build ID, source SHA, configuration digest, and image digest), not arbitrary provider payloads. Those read APIs are distinct from the customer-owned GitHub Actions build and deployment workers: the workers persist external run references, correlate terminal provider observations to the accepted operation and immutable artifact, and transition the durable Build or Deployment aggregate only after validating the result. Hub-managed `Deployment` and `EnvironmentInstance` lifecycle state has project-scoped persistence, environment-instance list/get APIs, and repository-scoped managed-deployment list/get APIs. Deployment requests enqueue generation-fenced worker execution; a configured Docker runtime deploys digest-pinned images on an internal network behind operator-managed HTTPS ingress, revalidates the running container sandbox and network isolation during health checks, and retires superseded generations. Environment cleanup coordinates resource and deployment deletion through durable workers, and endpoints are exposed only after health status is ready. A preview request creates an exact-commit build, may provision one catalog-approved PostgreSQL dependency, and may include a validated deployment plan. When a plan is included, build success and dependency readiness converge through a stable transactional-outbox handoff that creates and schedules the managed deployment once; build-only previews remain supported. Runtime database credentials are resolved from the ready, project/environment-associated resource at deployment time and passed only to the workload container. The project and repository scoped managed-deployment logs endpoint returns the current generation’s sanitized, bounded 64 KiB output tail; logs are persisted separately and atomically with a fenced deployment transition, and a new generation supersedes older output. Provider behavior is covered by unit and mocked-adapter tests; remote Docker, registry, and ingress behavior has not been verified against live infrastructure.

Deleting one managed deployment without deleting its whole environment instance marks that instance failed and clears its deployment readiness in the same transaction. The deployment worker then removes the provider workload durably; resources remain associated until explicit environment cleanup or expiration.

## Layer responsibilities

```mermaid
flowchart TD
    API["Presentation: FastAPI"] --> Facade["Module / Facade: authentication, OPA, transaction boundary"]
    Facade --> Mediator["Mediator"] --> Handler["Application handler"]
    Handler --> Domain["Domain behavior and invariants"]
    Handler --> Ports["Repository and provider contracts"]
    Adapters["Infrastructure adapters"] -.->|"implement"| Ports
    Adapters --> DB[("PostgreSQL")]
    Facade --> OPA["OPA"]
```

Sources: [Identity](../../src/identity/) · [Hub](../../src/hub/) · [Shared authorization](../../src/shared/authorization/)

For production delivery, configuring a GitHub environment requires selected reviewers and prevention of self-review. Hub reads the environment back after configuration to verify GitHub persisted those protections; if the repository or GitHub plan cannot enforce them, setup fails with a conflict before deployment credentials are uploaded. Production is never silently left unprotected.

GitHub Actions `head_sha` identifies the workflow revision executed by GitHub. Build correlation uses the workflow ID and accepted operation/build IDs; the application source commit is independently checked in the correlated build deployment metadata and artifact reference.
