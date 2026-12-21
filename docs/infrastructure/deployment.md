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

Organization administrators can register customer Linux VPS targets at `/api/v1/organizations/{organization_id}/servers`, request asynchronous SSH identity verification, read verification facts, and disconnect Hub management. Registration requires a dedicated non-root SSH user, passwordless sudo for approved configuration, the server's SHA256 host-key fingerprint, and an unencrypted SSH private key. Set the paired `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY` and `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID` through Doppler or the deployment environment; the API stores the private key encrypted and binds it to the server and organization. Verification rejects DNS results outside public address ranges, pins the selected IP to prevent DNS rebinding, requires the supplied host-key fingerprint, and runs a fixed read-only Linux inspection command with bounded runtime and output. Disconnect clears the encrypted credential and cancels queued operations. It returns a conflict while a server configuration operation is already running so an accepted Ansible process is not mistaken for having been interrupted.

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

The configured Docker database target can use either a Unix socket or verified HTTPS with mutual TLS. Set `BACKEND_DOCKER_TARGET_ID` and `BACKEND_DOCKER_TARGET_NAME` to register the selected operator-managed target; the default ID `local` preserves existing resource references. For a remote Docker Engine, set `BACKEND_DOCKER_URL` to its HTTPS origin, set `BACKEND_DOCKER_TLS_ENABLED=true`, and provide `BACKEND_DOCKER_TLS_CA_PEM`, `BACKEND_DOCKER_TLS_CERTIFICATE_PEM`, and `BACKEND_DOCKER_TLS_PRIVATE_KEY_PEM` through Doppler or the deployment runtime. Compose forwards only the PEM values to `task-worker`; they are not in the committed Compose configuration or API container. Configure `BACKEND_DOCKER_BIND_HOST` and `BACKEND_ADVERTISED_HOST` as private IP addresses reachable by authorized workloads. Public and loopback remote bindings are rejected. The worker stores the PEM material in a private temporary directory for the Docker SDK and removes it when the worker shuts down. A live remote Docker Engine and its network path are still required to verify this configuration end to end. The deployment currently selects one database target per runtime; changing its ID requires draining existing operations and migrating or retaining the old target configuration until all resource operations finish.

Set `BACKEND_POSTGRES_VERSION` to the PostgreSQL major or major.minor version represented by the approved `BACKEND_POSTGRES_IMAGE`. The same configured version is advertised in the resource catalog and checked by the worker before it invokes Docker, so a queued request cannot silently run a different PostgreSQL version after worker configuration changes.

Optional `BACKEND_BUILD_*` settings describe a distinct image-build target and capacity. The Compose contract forwards the target's public identity and endpoint to the API and worker; builder mutual-TLS material and registry username/password go only to `task-worker`. When `BACKEND_BUILD_PROVIDER_ENABLED=true`, `BACKEND_BUILD_TARGET_ISOLATED=true` is also required: this is an operator assertion that the remote builder is dedicated to untrusted source builds and has no control-plane or workload secrets. The API accepts immutable-commit build requests and persists their work in the transactional outbox; the worker claims each generation, retrieves that exact GitHub revision, explicitly requests BuildKit through Engine build API version 2 on the dedicated remote Docker host, publishes an immutable OCI digest, and persists completion. The adapter fails closed if the target does not support BuildKit and removes its temporary local image tag after each attempt. Build list/get APIs and a bounded SSE status endpoint expose queued, running, failed, and successful states; managed deployments have the equivalent status stream. Each stream polls through a project/repository-scoped Get query and rechecks authorization, but it does not persist event history. Enabling builds also requires a reachable builder, complete mutual-TLS material, a registry, credentials, and explicit capacity. Queued and running builds reserve one configured concurrency slot; per-build CPU and memory limits divide the target total evenly across those slots. Docker build does not enforce configured storage capacity, so the remote host must enforce a disk quota and clean BuildKit cache and abandoned build data. The isolated builder host also needs network egress controls for base-image retrieval and remote `ADD`; disabling network access for Docker build steps alone does not enforce host-level isolation. There is no live builder or registry integration test in this environment. Separate optional `BACKEND_DEPLOYMENT_*` settings configure a dedicated Docker HTTPS/mTLS deployment target, immutable registry pulls, an explicit `runsc` or `kata` sandbox runtime, and an operator-managed ingress container/domain. Workload containers publish no host ports and join an internal-only per-generation network. The preview API creates the environment and build from an open PR's exact head commit and may persist an accepted deployment plan. When configured, build success and database readiness trigger a durable handoff that creates and schedules the workload; build-only previews remain supported. Deployment requests can supply non-secret public runtime variables; the deployment specification persists them and the worker passes them only to the workload container. A preview may also request one catalog-approved PostgreSQL version. The database worker persists encrypted credentials and readiness; immediately before deployment, the worker revalidates the project/environment association and readiness in a short database transaction, decrypts the secret, and passes `DATABASE_URL` directly to the workload container. Secret values are not returned by the API or stored in deployment state/task payloads. Health verification and old-generation retirement run in the worker. Project members can request environment deletion, and a 60-second task sweep requests the same child cleanup after expiration; resource and deployment workers report absence before the aggregate becomes deleted. A separate 60-second GitHub poll requests cleanup when the recorded pull request closes. Environment cleanup cancels queued or running builds before scheduling child cleanup; the worker heartbeat closes active remote build or registry requests after claim revocation. There is no live builder, registry, database Docker, or deployment-target integration test in this environment. Do not enable these providers until their remote hosts and network isolation have been validated by the operator.

### Shared database and deployment Docker target

A preview that includes both PostgreSQL and a managed deployment requires the database and deployment target IDs to match. Configure `BACKEND_DOCKER_TARGET_ID` and `BACKEND_DEPLOYMENT_TARGET_ID` to the same value only when both worker adapters use the same Docker HTTPS origin and identical mutual-TLS CA, client certificate, and key. Settings reject shared IDs when the Docker Engine endpoint or TLS identity differs. The catalog combines the two capabilities under that target identity while build targets remain separate. If the IDs differ, a preview with both a database and deployment is rejected before it requests the database resource.

Each provisioned PostgreSQL resource has its own Docker bridge network with IP masquerading disabled. This keeps container initiated Internet egress blocked while allowing Docker to bind the database port to the configured host address; local targets bind to loopback. A deployment creates a separate internal per-generation network and attaches only its verified database dependency using a resource-specific DNS alias. The runtime validates Docker ownership labels, target identity, network isolation, and alias membership before starting the application, then detaches the dependency during cleanup. This provides database-backed previews without giving the application network access to unrelated resources or general egress. Local Docker PostgreSQL acceptance covers database startup, connection, restart recovery, lease renewal, and cleanup; operators must verify the equivalent bind address and firewall controls on remote Docker Engines.

On the next scheduled reconciliation or provision attempt, a legacy owned PostgreSQL container using `network_mode=none` or the prior internal resource network is checked against its expected image, limits, labels, port binding, and volume mounts. The provider records a migration marker before recreating the container and, when needed, its resource network; existing data and configuration volumes are preserved and the database is not reseeded. The marker lets a retry recover if the worker stops during migration. Unexpected container configuration, network attachments, or marker ownership fail closed. Local Docker acceptance exercises this path; back up database volumes before upgrading.

## AWS hosting target

```mermaid
---
config:
  theme: dark
---
flowchart TB
    Internet["Internet"]
    subgraph AWS["AWS Region"]
        subgraph VPC["VPC — 10.42.0.0/16"]
            IGW["Internet Gateway"]
            subgraph Public["Public Subnet — 10.42.1.0/24"]
                SG["Security Group<br/>HTTP / HTTPS"]
                EC2["EC2 Host<br/>Optional platform runtime"]
                EBS[("Encrypted EBS")]
                SG --> EC2
                EC2 --> EBS
            end
            IGW --> SG
        end
        ECR["Amazon ECR"]
        S3[("S3 Backups")]
        SSM["AWS Systems Manager"]
    end
    Internet --> IGW
    EC2 -->|Image pulls when configured| ECR
    EC2 -->|Backup uploads when configured| S3
    EC2 <-->|Management| SSM
```

Terraform defines one public subnet and EC2 host, internet routing, security groups, IAM, ECR, encrypted EBS and S3 backup infrastructure. Security groups allow HTTP/HTTPS and optional restricted SSH, not database ingress. ECR availability does not imply image mirroring by the current release workflow.

The AWS target does not provision an ALB or NAT Gateway. Managed RDS and ElastiCache are optional through `enable_managed_services`; the default remains the existing single EC2 host with Compose PostgreSQL and Redis. Provisioning AWS and deploying the application remain separate operational steps.

### Runtime profiles and managed services

The root `Dockerfile` is the only image used by the API, general Taskiq worker, outbox relay, schedulers, and Alembic job. `Dockerfile.infrastructure-worker` is reserved for the infrastructure worker and contains Terraform, Ansible, and SSH tooling. Each long-running Compose process has its own restart policy, init process, health check, and shutdown grace period. Worker and scheduler checks confirm the expected process is still present; Docker exposes unhealthy status for operator monitoring, while `unless-stopped` restarts a process that exits. Application containers drop Linux capabilities and disallow privilege gain. The migration job must succeed before application and worker services start; it checks the configured PostgreSQL URL and fails without applying a partial migration if the database stays unavailable.

Select Compose profiles deliberately:

| Runtime | Compose profiles | Database and broker |
| --- | --- | --- |
| Local development on macOS/Linux | `local-services` and `local-workers` | Compose PostgreSQL and Redis; bridge-network workers |
| EC2 single-host staging with Compose data services | `local-services` and `aws-workers` | Compose PostgreSQL and Redis; only the infrastructure worker uses host networking for EC2 instance-profile credentials |
| EC2 with managed data services | `aws-workers` | External RDS and TLS Redis/Valkey; no Compose PostgreSQL or Redis; only the infrastructure worker can reach EC2 metadata |

For local development, the repository scripts select the first profile pair. For single-host AWS staging, operate Docker from the release operator's workstation through an SSH Docker context and inject runtime settings with that operator's approved Doppler staging config. The EC2 host does not install or authenticate to Doppler. Configure `ssh_ingress_cidrs` and `ssh_key_name` for the operator's restricted SSH path, and use the `ubuntu` account installed by the host bootstrap. Do not activate both `local-workers` and `aws-workers`, which would start duplicate consumers. Only the specialized infrastructure worker uses host networking to obtain credentials from the instance profile with the existing IMDS hop limit of one. The general Taskiq worker and the API, OPA, relay, and schedulers remain bridged and cannot reach EC2 metadata. Bridge networking still permits access to VPC-private RDS and ElastiCache through the EC2 host's routing. Keep the optional AWS RDS and EC2 resource providers disabled unless a separate, least-privilege credential path is approved for the general worker. Compose does not mount Docker's socket into application services. An SSM-only rollout still needs a separately reviewed deployment workflow; the Terraform root creates an SSM-capable role but this repository has no active SSM release runner.

After the host data volume and Docker runtime are initialized, create a Docker context that reaches EC2 over the restricted SSH path. Load the SSH identity into the workstation's SSH agent. Configure immutable API, infrastructure-worker, and OPA image references and required runtime values in an operator-approved Doppler staging config; the repository's `dev` config remains intended for local development. The example uses `staging` as the config name; replace it if the approved Doppler config has another name.

```sh
docker context create ownlayer-staging --docker 'host=ssh://ubuntu@<ec2-public-ip>'
staging_doppler_config=staging
doppler run --config "$staging_doppler_config" -- \
  docker --context ownlayer-staging compose --env-file /dev/null \
  --profile local-services --profile aws-workers pull
doppler run --config "$staging_doppler_config" -- \
  docker --context ownlayer-staging compose --env-file /dev/null \
  --profile local-services --profile aws-workers up -d --wait --no-build
```

With managed RDS and ElastiCache enabled and reachable, omit the Compose data services:

```sh
doppler run --config "$staging_doppler_config" -- \
  docker --context ownlayer-staging compose --env-file /dev/null \
  --profile aws-workers pull
doppler run --config "$staging_doppler_config" -- \
  docker --context ownlayer-staging compose --env-file /dev/null \
  --profile aws-workers up -d --wait --no-build
```

The migration service runs once as part of startup and must complete successfully before API and worker containers are started. Set `API_IMAGE`, `INFRASTRUCTURE_IMAGE`, and `OPA_IMAGE` to the reviewed immutable release references; do not build release images on the staging host.

If the selected GHCR packages are private, authenticate the workstation's Docker client to GHCR using its credential helper before `pull`. Docker sends the registry authorization to the remote engine over the SSH transport for the image pull; do not place registry passwords in Compose environment variables or in Doppler runtime settings.

Set `enable_managed_services = true` only when intentionally switching the platform root to private RDS PostgreSQL and ElastiCache Redis. Those resources are in private subnets with no internet route, and their security groups accept traffic only from the platform host security group. RDS has encryption, deletion protection, automated backups, and a final snapshot; Redis has at-rest and in-transit encryption, replicas, automatic failover, and snapshots. No database or broker ports are opened to the Internet. Terraform outputs only non-secret endpoints and the RDS-managed Secrets Manager ARN. Resolve the RDS secret through an approved operator workflow and put the resulting `DATABASE_URL` in Doppler; URL-encode the password and do not copy credentials into Terraform outputs or tfvars. Configure `TASKIQ_REDIS_URL` in Doppler with the output `rediss://` endpoint. The root image includes CA certificates and the database URL must retain `sslmode=verify-full` and system CA verification. Validate TLS and credentials from the deployed EC2 host before enabling traffic.

Only the infrastructure worker can reach the EC2 instance profile. The default role has no customer role-assumption permissions; set `customer_aws_role_arns` to exact approved IAM role ARNs only when customer infrastructure execution is enabled and each target role's trust policy has been reviewed. The role also has ECR pull access limited to the Ownlayer repository, write-only access to the configured encrypted backup prefix, and SSM/CloudWatch permissions. Optional CloudWatch Agent SSM associations install the agent, collect Docker/syslog logs and host memory/disk metrics, and configure EC2/RDS/Redis alarms. Attach an SNS topic with `alarm_sns_topic_arn` if alerts must page an operator.

Run the Alembic job as a controlled release step before starting the new application version. Compose enforces this ordering for a single-host rollout; external orchestration should run the same image's migration command once, wait for success, then update API and worker processes. Back up PostgreSQL and verify a restore before a schema rollout, keep the previous immutable image available for rollback, and account for forward-only migrations when rolling code back. The transactional outbox remains in PostgreSQL and publication resumes after relay restart; Redis Streams consumer claims and recovery continue through the existing Taskiq schedulers. Do not remove PostgreSQL/Redis volumes during routine rollback.

The platform Terraform root remains one state. Existing resources retain their Terraform addresses while the former `main.tf` definitions are split into `network.tf`, `compute.tf`, `storage.tf`, and `iam.tf`; managed database, Redis, and monitoring resources use new addresses behind an explicit feature flag. No state move or migration is required for the existing host resources. CI formats, initializes without a backend, and validates all four Terraform roots with the pinned Terraform and provider lockfiles. This checks configuration only; it does not plan against, apply to, or verify a live AWS account.

### Managed database and container-provider evaluation

An opt-in AWS RDS PostgreSQL adapter is available for standalone resource requests. It uses the worker's AWS default credential chain, creates only encrypted instances with public access disabled in an operator-provided DB subnet group and security groups, assigns deterministic provider identifiers and ownership tags, bootstraps the application role over TLS with certificate verification, and waits for confirmed absence during deletion. Instance class and storage are fixed by the approved catalog, capacity is reserved before dispatch, and resource operation deadlines can be extended per target up to two hours. RDS target values are forwarded to the API and worker; `BACKEND_RDS_CA_CERTIFICATE_PEM` is required only by the worker and should contain the AWS RDS CA bundle. The AWS role needs the exact RDS create/describe/tag/delete actions and must be restricted to the configured target and `devhub:*` ownership tags. AWS requires `rds:AddTagsToResource` authorization when tags are included during resource creation ([AWS RDS tag-on-create permissions](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/security_iam_id-based-policy-examples-grant-permissions-tags-on-create.html)). Database connections use `sslmode=verify-full` and the supplied CA bundle ([AWS PostgreSQL TLS guidance](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/PostgreSQL.Concepts.General.SSL.html)).

To configure the target, set `BACKEND_RDS_PROVIDER_ENABLED=true`, region, target identity, PostgreSQL version, instance class, storage size in GiB, DB subnet-group name, JSON-encoded security-group IDs, per-instance CPU/memory, and target resource/CPU/memory/storage capacities with the corresponding `BACKEND_RDS_*` names in Compose. `BACKEND_RDS_CA_CERTIFICATE_PEM` goes only to `task-worker`. Supply AWS access through an attached worker role when available, or through the existing worker-only AWS credential variables. Configure the DB subnet group with private subnets and security-group ingress limited to the worker and the approved clients that need database access. The worker must run in that VPC or have an operator-approved private route. Disabling or changing the target does not migrate or delete existing databases; retain the old target settings until its durable resource operations complete.

This target is deliberately not accepted as a database dependency for Docker previews: those workloads require the database and deployment adapters to share a verified private network and resource-specific DNS alias. Configure the worker inside the same VPC or with an approved private route to provision and bootstrap RDS instances. The target is disabled by default, fake-client covered, and has not been verified against a live AWS account. Terraform does not create its DB subnet group, security groups, or RDS instances.

The current deployment provider contract is implemented by the remote Docker runtime, which supplies the configured sandbox runtime, isolated per-generation networks, health checks, and operator-managed ingress. There is no ECS adapter. ECS needs a separate deployment contract for task/service ownership, private networking, image-pull authorization, generation fencing, routing, health checks, and deletion confirmation; the Docker runtime contract does not model those AWS service operations. ECS remains disabled until that complete adapter and mocked lifecycle coverage are implemented.

Sources: [Compose](../../compose.yaml) · [AWS Terraform](../../infrastructure/terraform/aws-platform/) · [Infrastructure guide](../../infrastructure/README.md)

## Optional EC2 resource target

An optional EC2 virtual-machine resource target is available behind `BACKEND_EC2_VM_PROVIDER_ENABLED=false` by default. To enable it, configure the `BACKEND_EC2_VM_*` values forwarded by Compose: region, target identity, AMI ID and 12-digit AMI owner ID, image version, instance type, network-profile ID, subnet, JSON-encoded security-group ID tuple, instance-profile ARN, root-device name and volume size, per-instance CPU/memory, and target resource/CPU/memory/storage capacities. Capacity validation reserves the configured root disk for every allowed instance. Each accepted resource persists the exact AMI ID, AMI owner ID, image version, and network-profile ID in its typed virtual-machine specification. A later worker retry rejects a changed image or network profile instead of silently provisioning different infrastructure. The worker uses Boto3's standard AWS credential provider chain (prefer an attached workload role); optional `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_SESSION_TOKEN` are forwarded only to the worker. They are never required in the API container.

Before each launch, the adapter verifies that the subnet is available and does not auto-assign public IPv4 addresses, that configured security groups belong to that subnet's VPC, that the pinned AMI is available and owned by the configured account, and that workload security-group rules contain no CIDR or prefix-list sources/destinations. Configure `BACKEND_EC2_VM_ALLOWED_PEER_SECURITY_GROUP_IDS` as a JSON-encoded tuple of operator-approved private service or administration security-group IDs. Workload security groups may reference only these peer groups; references to groups attached to workloads are rejected to prevent VM-to-VM access. Both attached and peer groups must belong to the configured private subnet's VPC. The adapter launches one tagged instance with no public IP, IMDSv2 required, metadata tags disabled, an explicit instance profile, and an encrypted `gp3` root disk that is deleted with the instance. It uses a deterministic EC2 client token and ownership tags to recover retries and only terminates instances whose full ownership tags match. No SSH key or public ingress is configured by the provider.

The worker role needs EC2 describe/run/terminate/delete-volume/tag actions and `iam:PassRole` restricted to the configured instance profile. The instance profile should be limited to required management functions (for example Systems Manager if operators use SSM). This target provisions and tears down EC2 instances through the existing durable resource-operation worker. Cleanup finds all matching older resource generations and confirms that owned tagged EBS root volumes are gone; it deletes a detached owned volume left after instance termination and retries while detachment or deletion is still in progress. A project-scoped endpoint query exposes the private host and port only to the resource owner or a project admin after the VM is ready; it does not broker a session or manage SSH credentials. Operators must provide a private network route and approved credentials separately. No live AWS account test has been run; keep the target disabled until the operator supplies the AMI, private network, least-privilege roles, and verifies the account configuration.

For standard private ECR registry hosts (`<account>.dkr.ecr.<region>.amazonaws.com`), the task worker uses its AWS default credential chain to request a fresh registry token for each image push and deployment pull. Do not configure static ECR tokens in the `BACKEND_BUILD_REGISTRY_*` or `BACKEND_DEPLOYMENT_REGISTRY_*` username/password settings; worker validation rejects that configuration. The worker already receives the optional `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_SESSION_TOKEN` names through Compose, or it can use an attached workload role. Grant the worker `ecr:GetAuthorizationToken` plus repository-scoped push permissions for builds (`ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, and `ecr:PutImage`) and pull permissions for deployment (`ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer`, and `ecr:BatchCheckLayerAvailability`). GHCR and other OCI registries continue to use worker-only static username/password credentials. ECR authentication has unit and fake-provider coverage but has not been exercised against an AWS account or remote Docker host.

Build progress is available at `/api/v1/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/events`; managed deployment progress is available at `/api/v1/projects/{project_id}/repositories/{repository_id}/managed-deployments/{deployment_id}/events`. Both emit bounded server-sent status snapshots from the scoped Get query, rechecking authorization on each poll. `Last-Event-ID` suppresses a duplicate current snapshot, but the platform does not retain event history and reconnects may skip intermediate states. GitHub Actions workflow runs continue to use their scoped status and log queries.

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

The `outbox-relay` process continuously publishes committed PostgreSQL outbox messages to Redis Streams. It receives database and Taskiq broker settings only and does not receive customer-provider credentials. The Taskiq schedulers handle recovery and maintenance; they do not publish outbox rows.

The optional `infrastructure-worker` and `infrastructure-scheduler` services use a separate Taskiq stream for customer VPS verification and Terraform execution. The worker image is built from `Dockerfile.infrastructure-worker`; it alone contains `openssh-client`, Terraform, and the optional `ansible-core` dependency. The versioned customer Terraform blueprint and Ansible playbook are packaged under `src/worker/templates/` and copied into this image. The API, general worker, and scheduler images do not contain those tools. Set `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY` and `BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID` in the runtime secret source to enable server registration and verification. Compose forwards only these names; it does not define values. On an EC2 host, select the `aws-workers` profile to let this worker use the attached instance profile; local worker profiles do not receive AWS credentials. The worker receives no Docker endpoints, registry credentials, or general resource provisioning settings. AWS role permissions remain limited to the configured ECR/backup/SSM actions and exact customer role ARNs when explicitly configured.

For a verified server, an organization administrator can request the approved Docker Engine and Compose v2 runtime at `/api/v1/organizations/{organization_id}/servers/{server_id}/configure` and read its durable operation at `/configuration`. Acceptance stores the operation, encrypted deployment key, and outbox message atomically. The operation has a two-hour deadline, three bounded attempts, expiring claims, recovery, and a generation-fenced result. The isolated infrastructure worker resolves the organization-bound management SSH key in a short transaction, then runs `/app/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml` outside the transaction with a 30-minute subprocess timeout and bounded, non-persisted output. The playbook supports Debian 12+ and Ubuntu 22.04+, pins host identity using the registered fingerprint, and requires the existing root-owned, mode-0600 Developers-Hub ownership marker before managing a previously configured host. The old marker value is retained as a persisted customer-server identifier so existing installations remain recognizable. It refuses to adopt existing Docker/Podman packages, daemon files, or data without that marker. It creates a separate `developers-hub-deploy` account, installs a generated SSH key, and runs an independent rootless Docker daemon for customer GitHub Actions. The account receives no sudo or rootful Docker-group membership; its Docker socket and containers remain under the account UID. The playbook sets `net.ipv4.ip_unprivileged_port_start=0` so this daemon can bind the blueprint HTTP and HTTPS ports. Existing markers from the earlier rootful runtime are rejected for manual, data-preserving migration rather than switched automatically. Ansible errors are reduced to safe error codes. The release workflow publishes and scans this infrastructure image separately, then includes its digest in the tested Compose OCI artifact.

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
