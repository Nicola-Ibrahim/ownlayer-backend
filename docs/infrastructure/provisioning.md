# Customer provisioning and delivery

Customer provisioning runs inside Hub's isolated provisioning worker role. It is separate from
provisioning infrastructure used to operate Ownlayer itself. Versioned customer Terraform and
Ansible assets live in [`worker/src/worker/templates`](../../worker/src/worker/templates/).

## VPS registration and verification

Each accepted operation commits its state and outbox message together. The relay publishes to
RabbitMQ routes the confirmed command to TaskIQ and invokes the provisioning handler as shown in the
[durable message flow](../architecture/asynchronous-processing.md#durable-message-flow). The
sequences below focus on operation-specific provider effects and state changes.

```mermaid
sequenceDiagram
    participant Admin
    participant API as API / Facade / handler
    participant PG as PostgreSQL
    participant T as Provisioning TaskIQ worker
    participant H as Verification handler
    participant VPS as Customer VPS
    Admin->>API: Register host, trusted SSH fingerprint, and key
    API->>PG: Save server and encrypted key
    Admin->>API: Request verification
    API->>PG: Commit operation and outbox message
    Note over API,T: Relay confirms and routes the operation ID to the infrastructure RabbitMQ queue
    T->>H: Execute verification use case
    H->>PG: Claim operation in short transaction
    H->>VPS: Pin IP, verify host key, inspect
    VPS-->>H: Identity and runtime facts
    H->>PG: Revalidate claim and persist result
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
[backup and restore procedure](../../backend/src/hub/infra/hosting/templates/blueprints/fastapi-vps-postgresql/1.2.0/operations.md).

SSH credentials are encrypted and organization-scoped. API acceptance persists operation and
outbox state atomically. Workers claim and persist state in short transactions, then perform SSH
outside them. Disconnect is refused while configuration is running; disconnection removes Hub's
encrypted management/deployment credentials, not the VPS or application.

## VPS configuration

```mermaid
sequenceDiagram
    participant Admin
    participant API as API / Facade / handler
    participant BPG as Backend PostgreSQL
    participant WPG as Worker PostgreSQL
    participant T as Provisioning TaskIQ worker
    participant W as Configuration execution
    participant B as Private Backend execution API
    participant VPS
    Admin->>API: Request approved configuration
    API->>BPG: Commit business operation and command outbox message
    Note over API,T: Relay confirms and routes the command to the infrastructure queue
    T->>W: Accept command and claim Worker execution record
    W->>B: Retrieve authorized server context and SSH credential
    B-->>W: Current operation, server version, and credential
    W->>VPS: Run pinned Ansible playbook
    W->>WPG: Fence claim and persist execution outcome and result outbox message
    W-->>BPG: Result relay publishes bounded provider observation
    Note over BPG: Backend result handler revalidates operation and versions before state change
```

## Terraform plan

```mermaid
sequenceDiagram
    participant Admin
    participant API as API / Facade / handler
    participant BPG as Backend PostgreSQL
    participant WPG as Worker PostgreSQL
    participant T as Provisioning TaskIQ worker
    participant W as Terraform execution
    participant B as Private Backend execution API
    participant AWS
    Admin->>API: Register role, external ID, bucket
    API->>AWS: Verify customer role and state bucket
    AWS-->>API: Verified account and bucket facts
    API->>PG: Persist verified connection
    Admin->>API: Request blueprint plan
    API->>BPG: Commit run and command outbox message
    Note over API,T: Relay confirms and routes the command to the infrastructure queue
    T->>W: Accept command and claim Worker execution record
    W->>B: Retrieve authorized stack context and AWS credentials
    B-->>W: Current run, stack version, and scoped credentials
    W->>AWS: Assume customer role with short-lived credentials
    W->>AWS: Read state and save plan to S3
    AWS-->>W: Plan summary and actions
    W->>WPG: Fence claim and persist result outbox message
    W-->>BPG: Result relay publishes plan observation
    Note over BPG: Backend checks versions and persists the plan for approval
```

## Terraform approval and apply

```mermaid
sequenceDiagram
    participant Admin
    participant API as API / Facade / handler
    participant BPG as Backend PostgreSQL
    participant WPG as Worker PostgreSQL
    participant T as Provisioning TaskIQ worker
    participant W as Terraform execution
    participant B as Private Backend execution API
    participant AWS
    Admin->>API: Approve plan digest and charges
    API->>BPG: Persist approval
    Admin->>API: Apply approved plan
    API->>BPG: Commit apply command and outbox message
    Note over API,T: Relay confirms and routes the command to the infrastructure queue
    T->>W: Accept command and claim Worker execution record
    W->>B: Retrieve approved plan context and AWS credentials
    B-->>W: Current approval, digest, stack version, and scoped credentials
    W->>AWS: Download saved plan and verify digest
    W->>AWS: Apply approved plan
    AWS-->>W: Apply outputs
    W->>WPG: Fence claim and persist result outbox message
    W-->>BPG: Result relay publishes apply observation
    Note over BPG: Backend rechecks approval and versions before changing business state
```

Terraform execution is feature-gated and disabled by default. Hub runs only its pinned,
version-controlled `aws-fastapi-vps-postgresql` blueprint; customer-supplied Terraform source is
not executed. State and saved plans remain in the customer's S3 bucket and may contain sensitive
values. Plan approval binds to the exact digest and acknowledges AWS charges. Plans containing
delete/replace actions or resources outside the blueprint allowlist are rejected. There is no
destroy endpoint. Worker claims fence local execution and do not establish whether an interrupted
AWS apply changed infrastructure; request a fresh plan to observe state before another approval.
No live AWS integration has been verified.

Before deploying the Worker-owned execution schema, pause server configuration and Terraform
requests, let active operations finish, and drain their command outbox rows and infrastructure
RabbitMQ queues. Apply the Backend and Worker migrations with the matching application versions.
The Backend migration refuses to continue when legacy active operations or unpublished commands
remain; queue contents must also be checked because the database cannot inspect broker messages.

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

Sources: [VPS and Terraform application handlers](../../backend/src/hub/application/infrastructure/) · [customer templates](../../worker/src/worker/templates/) · [hosting templates](../../backend/src/hub/infra/hosting/templates/)
