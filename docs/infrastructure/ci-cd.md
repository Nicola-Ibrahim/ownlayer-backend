# Continuous Integration and Release Pipeline

[Architecture index](../README.md)

GitHub Actions validates code and publishes immutable API, worker, infrastructure-worker and OPA images. Application deployment and platform infrastructure provisioning are separate lifecycles. Neither is performed by the current CI or release workflows.

## Continuous integration

```mermaid
---
config:
  theme: dark
---
flowchart TD
    Change["Push / Pull Request"] --> CI["CI Workflow"]
    CI --> Quality["Lint, formatting and type checking"] --> Tests["Unit and integration tests"]
    Tests --> Policy["Authorization policy checks"] --> Container["Container acceptance"]
    Container --> Stack["Packaged Compose acceptance"] --> Result{"All checks pass?"}
    Result -->|Yes| OK["CI Successful"]
    Result -->|No| Fail["CI Failed"]
    classDef success fill:#17342e,stroke:#4ade80,color:#f1f5f9
    classDef failure fill:#33232a,stroke:#f87171,color:#f1f5f9
    class OK success
    class Fail failure
```

This summarizes validation concerns, not exact step ordering. CI also runs pinned Terraform formatting and backend-free validation for each Ownlayer Terraform root, checks the customer VPS Ansible playbook syntax, and runs OPA policy checks. Terraform validation is static: CI does not plan against or apply to AWS. Ansible validation checks syntax only; it does not configure a host.

## Release pipeline

```mermaid
---
config:
  theme: dark
---
flowchart TD
    Tag["Semantic Version Tag"] --> Auth["Verify Release Authorization"]
    Auth --> CI["Reusable CI Workflow"] --> Build["Build API, Worker, Infrastructure Worker<br/>and OPA Images for AMD64 and ARM64"]
    Build --> Scan["Scan Immutable Image Digests"]
    Scan --> Test["Packaged Acceptance"]
    Test --> Candidate["Verify Candidate Image Digests"]
    Candidate --> Promote["Promote Verified Image Digests"]
    Promote --> GHCR[("GitHub Container Registry")]
    classDef success fill:#17342e,stroke:#4ade80,color:#f1f5f9
    class Promote,GHCR success
```

Releases require authorized semantic tags on reviewed main history, `RELEASE_PUBLISH_ENABLED=true` and configured release-environment protections. Candidate image digests are scanned and tested in the disposable local Compose acceptance stack before promotion. Failed checks prevent downstream promotion. The workflow does not run database migrations, deploy application processes, call AWS, or provision infrastructure. The promoted version tags refer to the tested immutable digests.

## Published images

```mermaid
---
config:
  theme: dark
---
flowchart LR
    Release["Release Workflow"]
    subgraph Registry["GitHub Container Registry"]
        API["API Image"]
        Worker["Worker Image"]
        OPA["OPA Image"]
        Infrastructure["Infrastructure Worker Image"]
    end
    Release --> API
    Release --> Worker
    Release --> OPA
    Release --> Infrastructure
    Future["Separately approved application deployment"] -.->|Selects immutable digests| API
    Future -.-> Worker
    Future -.-> OPA
    Future -.-> Infrastructure
    Doppler["Doppler"] -.->|Runtime configuration| Future
```

Runtime secrets are not baked into published artifacts. AWS image mirroring is currently disabled. The dotted deployment flow is a target lifecycle contract, not an implemented workflow. A future application deployment must select published digests, run the API image's migration command once and wait for success, then roll out the selected API, worker, relay, scheduler and OPA versions. Worker, relay and scheduler use the same compatible worker image but run as independent processes. Deployment must not run Terraform. The current EC2 deployment role and host configuration are transitional and no active job uses them.

Platform infrastructure remains a separate operator-reviewed lifecycle: CI can validate configuration, while any future plan/apply process needs its own explicit approval and must not be triggered by an application commit or image release. There is currently no AWS provisioning job in these workflows. See the [deployment architecture](deployment.md) for the documented AWS-native runtime target and its implementation gaps.

Project onboarding can generate a customer-owned configuration proposal from the versioned
`fastapi-vps-postgresql` blueprint and publish it as a GitHub pull request. The generated Compose
stack keeps PostgreSQL data in a persistent volume, separates development and production Caddy
configuration, and stores only placeholders in `.env.example`. The pull request is never merged by
Hub. GitHub installations need repository content write and pull request write permissions; an
installation that lacks those permissions receives the provider's denied response. Onboarding
records the proposal and head commit. Project members can read the live PR state, including merge
status and the count of distinct reviewers whose latest approval applies to the current head. A
project administrator can explicitly accept the merged configuration; Hub rechecks the approved
head and merge state before persisting it and never merges on the customer's behalf. The proposed
customer-owned GitHub Actions workflows build the accepted source commit with pinned actions,
push immutable GHCR images, and write terminal GitHub Deployment records carrying the operation,
workflow run, source, configuration, environment, endpoint, and image identities. Service build and
persistent deployment requests are routed through durable customer-workflow tasks. Hub polls and
validates the provider run, exact terminal deployment record, immutable artifact digest, and public
health check before recording success. A successful dispatch alone is never treated as success.
Verified persistent deployments update the service/environment active-release record in the same
transaction as the deployment transition; failed candidates leave the prior active release intact.
Production promotion creates a new deployment for the same immutable development artifact rather
than rebuilding it. The generated workflow checks out the accepted configuration commit and uses
the customer-owned GitHub environment protections for production approval. A workflow failure
attempts to restore the prior image, but database migrations and customer runtime configuration can
prevent safe automatic rollback; the workflow reports the failure and does not mark the deployment
healthy. The generated workflow rolls back the application image only; it does not reverse schema
changes or restore a database. Apply migrations with the candidate image as a controlled one-off
before starting the new application, and keep schema changes
compatible with the active and candidate images through health verification. Take and verify a
backup before destructive changes. Restore a backup only as a separate, explicitly confirmed
recovery operation.

After the customer merges and an administrator accepts that exact approved head, onboarding can
configure the `development` and `production` GitHub environments. Hub writes the verified VPS
connection values as encrypted environment secrets and adds the selected production reviewers;
it records `delivery_configured` only after both environment updates succeed. If the external call
partially succeeds, the administrator can safely retry the idempotent configuration step. The
GitHub App installation must grant the repository `Environments` read/write permission. Private
repositories also need a GitHub plan that supports environments and environment secrets; required
reviewer protection for private repositories requires an eligible plan. GitHub documents these
limits in [deployment environment access](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments)
and the [environment secrets API](https://docs.github.com/en/rest/actions/secrets).

Sources: [CI workflow](../../.github/workflows/ci.yml) · [Release workflow](../../.github/workflows/release.yml)
