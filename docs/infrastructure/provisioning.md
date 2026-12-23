# Customer provisioning and delivery

Customer provisioning runs inside Hub's isolated provisioning worker role. It is separate from
provisioning infrastructure used to operate Ownlayer itself. Versioned customer Terraform and
Ansible assets live in [`src/worker/templates`](../../src/worker/templates/).

## VPS registration and verification

```mermaid
sequenceDiagram
    participant Admin
    participant API
    participant DB
    participant W as Worker
    participant VPS
    Admin->>API: Register host and trusted SSH fingerprint
    API->>DB: Save server and encrypted key
    Admin->>API: Start verification
    API->>DB: Commit operation and outbox
    W->>DB: Claim verification
    W->>VPS: Pin IP, verify host key, inspect
    VPS-->>W: Identity and runtime facts
    W->>DB: Revalidate claim and save result
```

The host-key fingerprint must come from an independent trusted channel. Verification rejects
non-public or disallowed destinations and pins the resolved address to prevent DNS rebinding.
Only fixed inspection and version-controlled Ansible are exposed; there is no public general-purpose
remote shell. The playbook requires the registered host identity and configures a separate
rootless deployment Docker daemon. Legacy rootful markers require a manual, data-preserving move to
a fresh supported host; do not remove safety markers or guards to force reconfiguration. Before
cutover, take a customer-controlled PostgreSQL dump, verify its checksum and `pg_restore --list`,
and rehearse restore on a separate host. Transfer it encrypted, configure separate environment
files and credentials, then switch DNS only after health checks pass. Keep the old host available
for rollback until the new host is verified. See the blueprint's
[backup and restore procedure](../../src/hub/infra/hosting/templates/blueprints/fastapi-vps-postgresql/1.2.0/operations.md).

SSH credentials are encrypted and organization-scoped. API acceptance persists operation and
outbox state atomically. Workers claim and persist state in short transactions, then perform SSH
outside them. Disconnect is refused while configuration is running; disconnection removes Hub's
encrypted management/deployment credentials, not the VPS or application.

## VPS configuration

```mermaid
sequenceDiagram
    participant Admin
    participant API
    participant DB
    participant W as Worker
    participant VPS
    Admin->>API: Request approved configuration
    API->>DB: Commit operation and outbox
    W->>DB: Claim configuration
    W->>VPS: Run pinned Ansible playbook
    W->>DB: Save bounded result
```

## Terraform plan

```mermaid
sequenceDiagram
    participant Admin
    participant API
    participant DB
    participant W as Worker
    participant AWS
    Admin->>API: Register role, external ID, bucket
    API->>AWS: Verify role and bucket
    Admin->>API: Request blueprint plan
    API->>DB: Commit run and outbox
    W->>DB: Claim run before provider work
    W->>AWS: Assume role with short-lived credentials
    W->>AWS: Read state and save plan to S3
    AWS-->>W: Plan summary and actions
    W->>DB: Save summary and plan digest
```

## Terraform approval and apply

```mermaid
sequenceDiagram
    participant Admin
    participant API
    participant DB
    participant W as Worker
    participant AWS
    Admin->>API: Approve plan digest and charges
    API->>DB: Persist approval
    Admin->>API: Apply approved plan
    API->>DB: Commit apply operation and outbox
    W->>DB: Claim apply operation
    W->>AWS: Download plan from S3 and verify digest
    W->>AWS: Apply outside database transaction
    W->>DB: Persist result
```

Terraform execution is feature-gated and disabled by default. Hub runs only its pinned,
version-controlled `aws-fastapi-vps-postgresql` blueprint; customer-supplied Terraform source is
not executed. State and saved plans remain in the customer's S3 bucket and may contain sensitive
values. Plan approval binds to the exact digest and acknowledges AWS charges. Plans containing
delete/replace actions or resources outside the blueprint allowlist are rejected. There is no
destroy endpoint. An expired apply claim is not blindly repeated because AWS may already have
changed; request a fresh plan to observe state before another approval. No live AWS integration has
been verified.

## Customer-owned build and deployment

```mermaid
flowchart LR
    Hub["Hub dispatches workflow"] --> GitHub["Customer GitHub Actions: test and build"]
    GitHub --> Registry["Immutable image digest in customer GHCR"]
    Registry --> Dev["Development VPS: pinned SSH and HTTPS health"]
    Dev --> Approval["Independent production reviewer approves"]
    Approval --> Prod["Production VPS: deploy the same digest"]
    Prod --> Observe["Hub reconciles deployment result"]
```

The GitHub workflow and registry are customer-owned. Hub dispatches and observes workflow runs;
dispatch acceptance alone is not build or deployment success. It verifies source/configuration
identity, immutable artifact digest, workflow/deployment correlation, and deployment health before
updating the active release. Production requires GitHub environment protection with a reviewer
other than the initiator. After handover, customers replace Hub-managed SSH secrets with their own
and can run the generated workflows without Hub.

Sources: [VPS and Terraform application handlers](../../src/hub/application/infrastructure/) · [customer templates](../../src/worker/templates/) · [hosting templates](../../src/hub/infra/hosting/templates/)
