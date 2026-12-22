# Deployment Architecture

[Architecture index](../README.md)

Docker Compose defines the local runtime. The optional customer AWS Terraform stack is feature-gated and has not been validated against a live account; see [customer-owned Terraform stacks](customer-terraform.md).

## Local runtime

```mermaid
---
config:
  theme: dark
---
flowchart TB
    Developer["Developer"] -->|Start workspace| Compose
    Doppler["Doppler"] -.->|Inject process environment| Compose
    Frontend["External Frontend"]
    subgraph Host["Docker Host"]
        subgraph Compose["Compose Network"]
            API["FastAPI"]
            OPA["OPA"]
            Worker["Taskiq Worker"]
            InfrastructureWorker["Isolated VPS and Terraform Worker"]
            Scheduler["Taskiq Scheduler"]
            InfrastructureScheduler["VPS Recovery Scheduler"]
            Migration["Alembic Migration"]
            Redis[("Redis")]
            DB[("PostgreSQL")]
            API --> OPA
            API --> DB
            Migration -->|Schema upgrades| DB
            Scheduler --> Redis
            Redis --> Worker
            Worker --> Redis
            Worker --> DB
            InfrastructureScheduler --> Redis
            Redis --> InfrastructureWorker
            InfrastructureWorker --> Redis
            InfrastructureWorker --> DB
        end
        Docker["Docker Engine"] --> Resource["Provisioned PostgreSQL Resource"]
        Worker -->|Configured Docker access| Docker
    end
    Frontend -->|HTTP| API
    API -->|REST| GitHub["GitHub API"]
    InfrastructureWorker -.->|Assume customer role when explicitly enabled| CustomerAWS["Customer AWS account"]
```

Alembic completes before the API and worker start. Database and broker state persist in Docker volumes. Docker-backed provider execution requires suitable host-specific access; the published stack does not include socket mounts.

GitHub connections use verified GitHub App installations exclusively. Configure `BACKEND_GITHUB_APP_ID`, `BACKEND_GITHUB_APP_PRIVATE_KEY`, and `BACKEND_GITHUB_APP_SLUG` for API and worker runtimes. The API also requires `BACKEND_GITHUB_CLIENT_ID`, `BACKEND_GITHUB_CLIENT_SECRET`, and `BACKEND_GITHUB_CALLBACK_URL`; configure these through Doppler. The callback and frontend origins must use HTTPS in production; production browser cookies must be secure. Installation tokens are minted with an App JWT and cached only until shortly before expiry. See [local GitHub App setup](github-app-local-development.md) for the localhost registration and test journey.

Organization administrators can register customer Linux VPS targets at `/api/v1/organizations/{organization_id}/servers`, request asynchronous SSH identity verification, read verification facts, and disconnect Hub management. Registration requires a dedicated non-root SSH user, passwordless sudo for approved configuration, the server's SHA256 host-key fingerprint, and an unencrypted SSH private key. Enable the capability with `BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED=true` and set the paired `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY` and `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID` through Doppler or the deployment environment for both the API and provisioning Worker; the API stores the private key encrypted and binds it to the server and organization. Verification rejects DNS results outside public address ranges, pins the selected IP to prevent DNS rebinding, requires the supplied host-key fingerprint, and runs a fixed read-only Linux inspection command with bounded runtime and output. Disconnect clears the encrypted credential and cancels queued operations. It returns a conflict while a server configuration operation is already running so an accepted Ansible process is not mistaken for having been interrupted.

For a configured customer deployment, revoke GitHub's access to the VPS before clearing Hub's server credential: a project administrator can call `DELETE /api/v1/projects/{project_id}/onboarding/delivery`. This removes the six Hub-managed deployment secrets from both GitHub environments and records the disconnection without stopping or deleting the running application. If a provider call fails partway through, retry the same request; onboarding remains in `delivery_disconnecting` until secret removal succeeds. The action workflows and GitHub environments remain in the customer repository. To keep deploying independently, the customer adds replacement values for `DEPLOYMENT_ENDPOINT_URL`, `DEPLOY_SSH_HOST`, `DEPLOY_SSH_PORT`, `DEPLOY_SSH_USER`, `DEPLOY_SSH_PRIVATE_KEY`, and `DEPLOY_SSH_HOST_KEY_FINGERPRINT` to the appropriate GitHub environment using customer-owned credentials. After that, the organization administrator can disconnect the server in Hub to erase its separately encrypted copy of the SSH key. These actions preserve the running services and database; infrastructure destruction is a separate, unavailable operation.

### Run the customer workflows without Hub

The generated build and deployment workflows do not call Hub. Before disconnecting, retain the
accepted service configuration, source and configuration commit SHAs, build configuration digest,
environment IDs, and current immutable image digest from the Hub deployment records. Replace the
Hub-owned deployment SSH key with a customer-owned key: replace the authorized key for the
`developers-hub-deploy` account on the VPS (do not leave the Hub public key installed), then set
the matching private key in each GitHub environment as `DEPLOY_SSH_PRIVATE_KEY`. The workflow
needs an unencrypted key; for example, generate a dedicated key with
`ssh-keygen -t ed25519 -N '' -f ./customer-deploy-key`, install its `.pub` file for the
deployment account, and store the private file only in GitHub's protected environment secrets.
Add the VPS hostname, SSH port, deployment username,
verified host-key fingerprint, and public HTTPS endpoint as the remaining environment secrets.
Restrict production deployments with GitHub environment reviewers and confirm that the repository
can read its GHCR package. Once these replacements work, disconnect Hub delivery to remove the
Hub-managed copies of the six secrets, then disconnect server management to erase Hub's encrypted
SSH keys. Neither operation stops or deletes the running service.

To release independently, run **Ownlayer build** from GitHub Actions with the desired
immutable source commit, the retained build configuration digest, and target architecture. Supply
new UUIDs for `operation_id` and `build_id`; after handover these are GitHub record correlation
values and do not refer to Hub records. Read the resulting immutable GHCR digest from the build's
GitHub Actions run summary. Then run **Ownlayer deploy** with fresh UUIDs for `operation_id`
and `deployment_id`, the same `build_id`, source commit and image digest, the accepted
configuration commit and digest, and the chosen environment ID and name. These UUIDs are likewise
correlation metadata only after handover. The workflow still checks out the selected immutable
configuration revision, waits for production environment protection, deploys the digest, verifies
HTTPS health, and attempts to restore the previous image if the candidate is unhealthy.

The configured Docker database target can use either a Unix socket or verified HTTPS with mutual TLS. Set `BACKEND_DOCKER_TARGET_ID` and `BACKEND_DOCKER_TARGET_NAME` to register the selected operator-managed target; the default ID `local` preserves existing resource references. For a remote Docker Engine, set `BACKEND_DOCKER_URL` to its HTTPS origin, set `BACKEND_DOCKER_TLS_ENABLED=true`, and provide `BACKEND_DOCKER_TLS_CA_PEM`, `BACKEND_DOCKER_TLS_CERTIFICATE_PEM`, and `BACKEND_DOCKER_TLS_PRIVATE_KEY_PEM` through Doppler or the deployment runtime. The local Worker process retrieves these values through the Doppler CLI; production deployment should inject them only into the Worker process. Configure `BACKEND_DOCKER_BIND_HOST` and `BACKEND_ADVERTISED_HOST` as private IP addresses reachable by authorized workloads. Public and loopback remote bindings are rejected. The worker stores the PEM material in a private temporary directory for the Docker SDK and removes it when the worker shuts down. A live remote Docker Engine and its network path are still required to verify this configuration end to end. The deployment currently selects one database target per runtime; changing its ID requires draining existing operations and migrating or retaining the old target configuration until all resource operations finish.

Set `BACKEND_POSTGRES_VERSION` to the PostgreSQL major or major.minor version represented by the approved `BACKEND_POSTGRES_IMAGE`. The same configured version is advertised in the resource catalog and checked by the worker before it invokes Docker, so a queued request cannot silently run a different PostgreSQL version after worker configuration changes.

Optional `BACKEND_BUILD_*` settings describe a distinct image-build target and capacity. The local API and Worker retrieve their configuration through Doppler; production deployment must inject builder identity, endpoint, mutual-TLS material, and registry credentials into only the process that needs them. When `BACKEND_BUILD_PROVIDER_ENABLED=true`, `BACKEND_BUILD_TARGET_ISOLATED=true` is also required: this is an operator assertion that the remote builder is dedicated to untrusted source builds and has no control-plane or workload secrets. The API accepts immutable-commit build requests and persists their work in the transactional outbox; the worker claims each generation, retrieves that exact GitHub revision, explicitly requests BuildKit through Engine build API version 2 on the dedicated remote Docker host, publishes an immutable OCI digest, and persists completion. The adapter fails closed if the target does not support BuildKit and removes its temporary local image tag after each attempt. Build list/get APIs and a bounded SSE status endpoint expose queued, running, failed, and successful states; managed deployments have the equivalent status stream. Each stream polls through a project/repository-scoped Get query and rechecks authorization, but it does not persist event history. Enabling builds also requires a reachable builder, complete mutual-TLS material, a registry, credentials, and explicit capacity. Queued and running builds reserve one configured concurrency slot; per-build CPU and memory limits divide the target total evenly across those slots. Docker build does not enforce configured storage capacity, so the remote host must enforce a disk quota and clean BuildKit cache and abandoned build data. The isolated builder host also needs network egress controls for base-image retrieval and remote `ADD`; disabling network access for Docker build steps alone does not enforce host-level isolation. There is no live builder or registry integration test in this environment. Separate optional `BACKEND_DEPLOYMENT_*` settings configure a dedicated Docker HTTPS/mTLS deployment target, immutable registry pulls, an explicit `runsc` or `kata` sandbox runtime, and an operator-managed ingress container/domain. Workload containers publish no host ports and join an internal-only per-generation network. The preview API creates the environment and build from an open PR's exact head commit and may persist an accepted deployment plan. When configured, build success and database readiness trigger a durable handoff that creates and schedules the workload; build-only previews remain supported. Deployment requests can supply non-secret public runtime variables; the deployment specification persists them and the worker passes them only to the workload container. A preview may also request one catalog-approved PostgreSQL version. The database worker persists encrypted credentials and readiness; immediately before deployment, the worker revalidates the project/environment association and readiness in a short database transaction, decrypts the secret, and passes `DATABASE_URL` directly to the workload container. Secret values are not returned by the API or stored in deployment state/task payloads. Health verification and old-generation retirement run in the worker. Project members can request environment deletion, and a 60-second task sweep requests the same child cleanup after expiration; resource and deployment workers report absence before the aggregate becomes deleted. A separate 60-second GitHub poll requests cleanup when the recorded pull request closes. Environment cleanup cancels queued or running builds before scheduling child cleanup; the worker heartbeat closes active remote build or registry requests after claim revocation. There is no live builder, registry, database Docker, or deployment-target integration test in this environment. Do not enable these providers until their remote hosts and network isolation have been validated by the operator.

### Shared database and deployment Docker target

A preview that includes both PostgreSQL and a managed deployment requires the database and deployment target IDs to match. Configure `BACKEND_DOCKER_TARGET_ID` and `BACKEND_DEPLOYMENT_TARGET_ID` to the same value only when both worker adapters use the same Docker HTTPS origin and identical mutual-TLS CA, client certificate, and key. Settings reject shared IDs when the Docker Engine endpoint or TLS identity differs. The catalog combines the two capabilities under that target identity while build targets remain separate. If the IDs differ, a preview with both a database and deployment is rejected before it requests the database resource.

Each provisioned PostgreSQL resource has its own Docker bridge network with IP masquerading disabled. This keeps container initiated Internet egress blocked while allowing Docker to bind the database port to the configured host address; local targets bind to loopback. A deployment creates a separate internal per-generation network and attaches only its verified database dependency using a resource-specific DNS alias. The runtime validates Docker ownership labels, target identity, network isolation, and alias membership before starting the application, then detaches the dependency during cleanup. This provides database-backed previews without giving the application network access to unrelated resources or general egress. Local Docker PostgreSQL acceptance covers database startup, connection, restart recovery, lease renewal, and cleanup; operators must verify the equivalent bind address and firewall controls on remote Docker Engines.

On the next scheduled reconciliation or provision attempt, a legacy owned PostgreSQL container using `network_mode=none` or the prior internal resource network is checked against its expected image, limits, labels, port binding, and volume mounts. The provider records a migration marker before recreating the container and, when needed, its resource network; existing data and configuration volumes are preserved and the database is not reseeded. The marker lets a retry recover if the worker stops during migration. Unexpected container configuration, network attachments, or marker ownership fail closed. Local Docker acceptance exercises this path; back up database volumes before upgrading.

## Target AWS-native Ownlayer runtime

```mermaid
---
config:
  theme: dark
---
flowchart TB
    Users["Users and frontend"] --> API["FastAPI runtime"]
    API --> OPA["OPA policy service"]
    API --> PG[("Managed PostgreSQL")]
    API --> Redis[("Managed Redis Streams")]
    Relay["Independent outbox relay"] --> PG
    Relay --> Redis
    Redis --> General["General application workers"]
    Redis --> Infra["Isolated infrastructure workers"]
    Schedulers["Scheduler processes"] --> Redis
    General --> PG
    Infra --> PG
    Infra --> Customer["Customer infrastructure / providers"]
    Registry[("Immutable image registry")] --> API
    Registry --> General
    Registry --> Infra
    API --> Objects[("Object storage for application artifacts")]
    Doppler["Doppler runtime configuration"] -.-> API
    Doppler -.-> General
    Doppler -.-> Infra
    Doppler -.-> Relay
    Doppler -.-> Schedulers
```

This is the target architecture, not a deployed AWS design. It documents the runtime separation Ownlayer needs: FastAPI, general application workers, separately isolated infrastructure workers, independent outbox relay, scheduler processes, managed PostgreSQL, managed Redis, object storage, an immutable image registry, and OPA. Runtime configuration and secrets come from Doppler. Placement, network topology, workload identities, service definitions, IAM, storage policies, observability and deployment automation remain to be designed and reviewed. This phase adds no AWS resources, task definitions, IAM policies, or deployment workflow.

The Worker image does not provide a Docker daemon. Local Compose mounts the developer's Docker socket only into the explicit `local-docker-worker` profile; do not carry that host-socket mount into ECS or another production runtime. The current BuildKit builder and managed container deployment adapters require separate reachable Docker Engine endpoints, with dedicated mutual-TLS identities and the documented isolation controls. Credentials for those endpoints must not be sent to the API, scheduler, relay or provisioning Worker. AWS-native deployment must either provide separately isolated remote execution targets for those capabilities or keep them disabled; the local Docker-backed provider cannot be assumed to work on Fargate. EC2/RDS resource providers use AWS APIs instead. The provisioning Worker runs Terraform and Ansible as subprocesses and needs its own isolated workload identity and outbound access to configured customer targets. These constraints need an execution-pool and IAM design before production deployment.

Application releases and platform infrastructure have separate lifecycles. A future application deployment must select an already-published immutable image digest, run its migration command once and wait for success, then roll out the API and each required worker/runtime process. An application release never applies Terraform. Platform infrastructure changes require their own reviewed plan and explicit approval. Current CI only formats and validates Terraform without an AWS backend; current release publishes and verifies images but does not deploy them.

### Local development and retained transitional host

The root `compose.yaml` is exclusively for local development and integration testing. Use `scripts/dev.sh up`; the script disables Compose `.env` loading and connects through the authenticated Doppler CLI. The Compose project name remains `devops-hub` so PostgreSQL and Redis retain existing local volumes. `src/api/Dockerfile`, `src/worker/Dockerfile`, and `policies/Dockerfile` independently build the API, Worker, and OPA images. The API image contains neither Terraform, Ansible, SSH execution tooling, nor customer templates. The shared Worker image contains those tools and templates for the separately configured provisioning role. The optional `infrastructure` Compose profile starts the provisioning worker and its scheduler; it does not provision Ownlayer's AWS infrastructure. At container startup, Doppler retrieves settings through code-owned role allowlists: migration receives database settings, the API receives its backend settings without build/deployment endpoint credentials, application Worker receives its execution settings without customer-server management keys, and Relay/Schedulers receive only database or TaskIQ settings. Optional provider secrets must be added to both Doppler and the role's allowlist before enabling that provider. The current dev Doppler config has no customer infrastructure credentials, so those feature gates remain disabled. Compose uses a short-lived root bootstrap with only `SETUID`, `SETGID`, and `SETPCAP`; `setpriv` starts application processes as UID 10001 with no capabilities so they cannot read the bootstrap token from the init process. Secrets are not baked into images or release artifacts. CI and production runtimes may inject role-specific environment variables directly without Doppler.

The existing EC2 single-host configuration under [`deployment/`](../../deployment/README.md) is legacy/transitional. It retains its Terraform state backend and resource addresses, but it is not the AWS-native target. Its optional managed RDS/Redis and customer RDS/EC2 provider features remain disabled unless an operator explicitly configures them. They have not been verified against a live AWS account. No active CI or release workflow applies Terraform or deploys Ownlayer to that host. Detailed runbooks in the transitional directory should be used only for authorized operator-reviewed continuity and recovery work.

Sources: [Local Compose](../../compose.yaml) · [Transitional AWS Terraform](../../deployment/terraform/aws-platform/) · [Platform deployment and operations](../../deployment/README.md)

## Optional EC2 resource target

An optional EC2 virtual-machine resource target is available behind `BACKEND_EC2_VM_PROVIDER_ENABLED=false` by default. To enable it, configure the `BACKEND_EC2_VM_*` settings in Doppler for local development and inject them only into the Worker process in production: region, target identity, AMI ID and 12-digit AMI owner ID, image version, instance type, network-profile ID, subnet, JSON-encoded security-group ID tuple, instance-profile ARN, root-device name and volume size, per-instance CPU/memory, and target resource/CPU/memory/storage capacities. Capacity validation reserves the configured root disk for every allowed instance. Each accepted resource persists the exact AMI ID, AMI owner ID, image version, and network-profile ID in its typed virtual-machine specification. A later worker retry rejects a changed image or network profile instead of silently provisioning different infrastructure. The worker uses Boto3's standard AWS credential provider chain (prefer an attached workload role); optional `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_SESSION_TOKEN` are worker-only. They are never required in the API container.

Before each launch, the adapter verifies that the subnet is available and does not auto-assign public IPv4 addresses, that configured security groups belong to that subnet's VPC, that the pinned AMI is available and owned by the configured account, and that workload security-group rules contain no CIDR or prefix-list sources/destinations. Configure `BACKEND_EC2_VM_ALLOWED_PEER_SECURITY_GROUP_IDS` as a JSON-encoded tuple of operator-approved private service or administration security-group IDs. Workload security groups may reference only these peer groups; references to groups attached to workloads are rejected to prevent VM-to-VM access. Both attached and peer groups must belong to the configured private subnet's VPC. The adapter launches one tagged instance with no public IP, IMDSv2 required, metadata tags disabled, an explicit instance profile, and an encrypted `gp3` root disk that is deleted with the instance. It uses a deterministic EC2 client token and ownership tags to recover retries and only terminates instances whose full ownership tags match. No SSH key or public ingress is configured by the provider.

The worker role needs EC2 describe/run/terminate/delete-volume/tag actions and `iam:PassRole` restricted to the configured instance profile. The instance profile should be limited to required management functions (for example Systems Manager if operators use SSM). This target provisions and tears down EC2 instances through the existing durable resource-operation worker. Cleanup finds all matching older resource generations and confirms that owned tagged EBS root volumes are gone; it deletes a detached owned volume left after instance termination and retries while detachment or deletion is still in progress. A project-scoped endpoint query exposes the private host and port only to the resource owner or a project admin after the VM is ready; it does not broker a session or manage SSH credentials. Operators must provide a private network route and approved credentials separately. No live AWS account test has been run; keep the target disabled until the operator supplies the AMI, private network, least-privilege roles, and verifies the account configuration.

For standard private ECR registry hosts (`<account>.dkr.ecr.<region>.amazonaws.com`), the task worker uses its AWS default credential chain to request a fresh registry token for each image push and deployment pull. Do not configure static ECR tokens in the `BACKEND_BUILD_REGISTRY_*` or `BACKEND_DEPLOYMENT_REGISTRY_*` username/password settings; worker validation rejects that configuration. Supply optional AWS credentials only to the Worker role that performs the provider call, or use an attached workload role. Grant the worker `ecr:GetAuthorizationToken` plus repository-scoped push permissions for builds (`ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, and `ecr:PutImage`) and pull permissions for deployment (`ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer`, and `ecr:BatchCheckLayerAvailability`). GHCR and other OCI registries continue to use worker-only static username/password credentials. ECR authentication has unit and fake-provider coverage but has not been exercised against an AWS account or remote Docker host.

## Optional customer RDS database target

The optional AWS RDS PostgreSQL adapter provisions customer resources for standalone resource requests; it is separate from Ownlayer's platform database architecture. It uses the provisioning Worker's AWS default credential chain, creates encrypted instances with public access disabled in operator-provided DB subnet groups and security groups, assigns deterministic provider identifiers and ownership tags, bootstraps the application role over TLS with certificate verification, and waits for confirmed absence during deletion. Instance class and storage are fixed by the approved catalog, capacity is reserved before dispatch, and operation deadlines can be extended per target up to two hours. `BACKEND_RDS_CA_CERTIFICATE_PEM` is required only by the provisioning Worker. The worker role needs exact RDS create/describe/tag/delete actions restricted to the configured target and `devhub:*` ownership tags. AWS requires `rds:AddTagsToResource` authorization when tags are included during resource creation ([AWS RDS tag-on-create permissions](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/security_iam_id-based-policy-examples-grant-permissions-tags-on-create.html)). Database connections use `sslmode=verify-full` and the supplied CA bundle ([AWS PostgreSQL TLS guidance](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/PostgreSQL.Concepts.General.SSL.html)).

Configure the corresponding `BACKEND_RDS_*` runtime settings for region, target identity, PostgreSQL version, instance class, storage, DB subnet group, security-group IDs, per-instance resources and target capacity. `BACKEND_RDS_CA_CERTIFICATE_PEM` goes only to the provisioning Worker. Use an attached worker role when available; otherwise provide worker-only AWS credentials. The worker must run in the configured VPC or have an operator-approved private route. Disabling or changing the target does not migrate or delete existing databases; retain its settings until durable resource operations finish. This provider is fake-client tested but has not been validated against a live AWS account. Terraform does not create its DB subnet group, security groups or RDS instances.

Authenticated progress streams are available for resource operations (`/api/v1/projects/{project_id}/resource-operations/{operation_id}/events`), builds, managed deployments, source preparations, preview environment instances, VPS verification and configuration, and Terraform runs. Accepted responses include a status URL, an event URL, and a `Location` header pointing to the status resource. Each stream reads through its existing scoped Get query and rechecks authorization while open. `Last-Event-ID` suppresses a duplicate current snapshot, but no event history is stored, so reconnects can skip intermediate states; clients should refresh the status URL after reconnecting. Resource operation streams use PostgreSQL notifications with polling fallback; other streams poll every two seconds. Streams close at terminal state or after a bounded timeout. Nginx sends exact event-stream routes directly to FastAPI with buffering and caching disabled and a 31-minute proxy timeout. GitHub Actions workflow runs continue to use their scoped status and log queries.

`tests/acceptance/test_preview_lifecycle.py` exercises PR acceptance, immutable-source build completion, PostgreSQL readiness, deployment handoff, health verification, and environment cleanup through the real application handlers and domain models. It uses deterministic provider fakes, so it verifies orchestration and lifecycle invariants but does not replace live GitHub, Docker, registry, or AWS acceptance.
## Database schema

`migrations/versions/initial_schema.py` is the single current schema snapshot for clean installs.
It defines the schema represented by the current ORM models and does not upgrade databases created
from the retired migration chain. Apply it only to an empty database. Recreate the local database
before running `alembic upgrade head`; this removes existing data. The old migration history is
intentionally not retained in this reset-only development baseline.

After schema creation, authenticated beta users create organizations through the API. Organization
owners and administrators invite existing beta accounts by user ID; invitees list and accept their
invitations. Project creation is organization-scoped. No public registration or automatic project
access from organization membership is enabled.

## Customer infrastructure worker

The `outbox-relay` process continuously publishes committed PostgreSQL outbox messages to Redis Streams. It needs database and Taskiq broker settings only; it does not require customer-provider credentials. The Taskiq schedulers handle recovery and maintenance; they do not publish outbox rows.

The optional `provisioning-worker` and `provisioning-scheduler` Compose services use a separate TaskIQ stream for customer VPS verification and Terraform execution. They use the same Worker image as application tasks but run as independent processes with separate concurrency and provider configuration. Enable server execution only when the API and provisioning worker receive `BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED=true` and the paired `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY` and `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID`. Locally, configure these through Doppler and start the infrastructure profile with `scripts/dev.sh up --infrastructure`; startup refuses the default profile when server or Terraform execution is enabled. Production must pass only the settings and workload identity required by each process. When disabled, server verification and configuration commands fail before writing an operation or outbox message. When enabled, a temporary worker outage leaves accepted work durable for recovery. The Terraform feature gate remains independent. The provisioning worker receives no general Docker endpoints or registry credentials. AWS role permissions remain limited to configured actions and exact customer role ARNs when explicitly configured.

For a verified server, an organization administrator can request the approved Docker Engine and Compose v2 runtime at `/api/v1/organizations/{organization_id}/servers/{server_id}/configuration` and read its durable operation at the same path. Acceptance stores the operation, encrypted deployment key, and outbox message atomically. The operation has a two-hour deadline, three bounded attempts, expiring claims, recovery, and a generation-fenced result. The provisioning Worker resolves the organization-bound management SSH key in a short transaction, then runs `/app/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml` outside the transaction with a 30-minute subprocess timeout and bounded, non-persisted output. The playbook supports Debian 12+ and Ubuntu 22.04+, pins host identity using the registered fingerprint, and requires the existing root-owned, mode-0600 Developers-Hub ownership marker before managing a previously configured host. The old marker value is retained as a persisted customer-server identifier so existing installations remain recognizable. It refuses to adopt existing Docker/Podman packages, daemon files, or data without that marker. It creates a separate `developers-hub-deploy` account, installs a generated SSH key, and runs an independent rootless Docker daemon for customer GitHub Actions. The account receives no sudo or rootful Docker-group membership; its Docker socket and containers remain under the account UID. The playbook sets `net.ipv4.ip_unprivileged_port_start=0` so this daemon can bind the blueprint HTTP and HTTPS ports. Existing markers from the earlier rootful runtime are rejected for manual, data-preserving migration rather than switched automatically. Ansible errors are reduced to safe error codes. The Worker image is published and scanned once; it is reused for every execution role.

The FastAPI/PostgreSQL blueprint generates a Caddy reverse proxy with automatic HTTPS, separate Compose files for development and production, persistent Docker volumes, a protected environment-file example, and manual PostgreSQL backup and restore scripts. The configuration PR documents the required environment-file setup; it intentionally does not create database credentials on the server. The Ansible playbook configures UFW with inbound SSH, HTTP, and HTTPS access when UFW is inactive, and preserves an already active UFW policy while adding the HTTP and HTTPS rules. It refuses to enable a new firewall when it finds unrelated public listeners, refuses an existing process on ports 80 or 443, and stops when firewalld or nftables is active. The customer must review those refusal cases and any existing UFW rules. The deployment workflow installs a rootless systemd user backup timer per environment after copying the approved configuration. Backups stay local to each VPS and are not automatically encrypted, transferred off-site, expired, or monitored; configure those controls before relying on production hosting. Ansible does not create workload `.env` files.

Repository source inspection is accepted as a durable source-preparation operation. The API does not download archives during a request: it records a scoped operation and outbox message, then the worker resolves an immutable GitHub commit and stores bounded inspection facts. Hosting configuration publication checks collisions against the repository's current default branch. Existing files are never replaced automatically; a differing generated file blocks publication and requires a customer decision.

### Moving an earlier rootful installation to the supported rootless runtime

The current playbook deliberately refuses to reconfigure a server whose legacy Developers-Hub marker
identifies the older rootful runtime. Do not remove the marker, Docker data directory, or package
guard to force the playbook through. Move each environment to a fresh, supported VPS instead:

1. Lower the DNS TTL in advance and record the current deployment and environment settings.
2. Register and verify a new VPS, configure its supported runtime, and deploy the reviewed
   configuration there. Keep the existing server serving traffic during this preparation.
3. On the old server, create a verified PostgreSQL dump from the environment directory that
   contains `compose.yaml`, its environment overlay, and `.env`. For a production database:

   ```bash
   cd /var/lib/developers-hub/services/<service-id>/production
   export DOCKER_HOST=unix:///var/run/docker.sock
   umask 077
   mkdir -p /secure/path && chmod 700 /secure/path
   docker compose -f compose.yaml -f compose.production.yaml exec -T database \
     sh -ec 'pg_dump --username="$POSTGRES_USER" --format=custom --no-owner --no-acl \
       --dbname="$POSTGRES_DB"' > /secure/path/postgres-production.dump
   docker compose -f compose.yaml -f compose.production.yaml exec -T database \
     pg_restore --list < /secure/path/postgres-production.dump > /dev/null
   (cd /secure/path && sha256sum postgres-production.dump > postgres-production.dump.sha256)
   chmod 600 /secure/path/postgres-production.dump /secure/path/postgres-production.dump.sha256
   ```

   For development, use its environment directory and `compose.development.yaml`. Do not copy
   Docker's live data directory while containers are running.
4. Transfer the dump and its `.sha256` sidecar through an encrypted channel to the new server and
   restore them using the procedure delivered with the blueprint. Keep the two backup files
   together so the restore script can verify integrity. Transfer application environment files
   through a separate secure channel; they are intentionally not included in the repository or
   database dump.
5. Verify the application, database, HTTPS endpoint, and a representative customer operation on
   the new server. Then update DNS and observe the new environment before retiring the old one.
6. Keep the old server and a verified backup available through the agreed rollback window. Avoid
   accepting writes on both databases during cutover. Retire the old server only after the owner
   confirms the new deployment and backup.

This is a customer-operated, data-preserving migration procedure; Hub does not copy server files,
change DNS, or perform the cutover.
