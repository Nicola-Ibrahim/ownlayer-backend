# Ownlayer — Customer-Owned Hosting Platform Transformation

## 1. Objective

Transform the existing Ownlayer backend into a self-service hosting and DevOps automation platform for individual developers and small development teams.

The platform should help customers transform existing application source code into a deployed, maintainable software system running on infrastructure they own.

Unlike a conventional PaaS, Ownlayer should not require customers to host applications on infrastructure owned by the platform.

Customers should retain ownership of:

- Source code and GitHub repositories.
- Virtual machines and cloud accounts.
- Application configuration.
- Container images.
- CI/CD workflows.
- Terraform configuration and state.
- Application databases and persistent data.

Ownlayer provides onboarding, infrastructure automation, configuration generation, deployment management, operational visibility, and optional managed development capabilities.

A customer should be able to stop using Ownlayer without losing their application, infrastructure, deployment pipeline, or data.

## 2. Finalized product decisions

Treat the following decisions as established requirements:

| Aspect | Decision |
| --- | --- |
| Target customers | Individual developers and small teams |
| Product | Customer-owned hosting and DevOps automation platform |
| Source onboarding | Existing GitHub repositories and local source-code import |
| Initial infrastructure | Existing customer-owned VPS instances |
| Future infrastructure | Terraform-managed cloud provisioning |
| Default delivery | Customer-owned GitHub Actions |
| Optional delivery | Existing Hub-managed builds and deployments |
| Temporary resources | Retain as additional development capabilities |
| Infrastructure ownership | Customer-owned repositories, infrastructure and Terraform state |
| Project structure | Multiple repositories and deployable services per project |
| Availability | Multi-tenant, invitation-only beta |
| Initial runtime | Docker Compose |
| Server configuration | Controlled Ansible execution |
| Initial application blueprint | FastAPI with PostgreSQL |
| Initial environments | Development and production |

Do not expand the product into unrestricted public hosting or a general-purpose cloud management platform during this refactoring.

## 3. Inspect the existing implementation

Begin by inspecting the current repository and comparing it against the previously reviewed commit:

`f4291d29f6e8ca0d779e124ed3730a80db01a93d`

Use the current repository state as the actual implementation baseline.

Inspect:

- Hub and Identity domain models.
- Application use cases and interfaces.
- Persistence repositories and SQLAlchemy models.
- GitHub integration and authentication.
- Build and deployment adapters.
- Environment lifecycle.
- Resource provisioning.
- Worker execution and transaction ownership.
- Authorization policies and authorization facts.
- Dependency injection.
- API routes and contracts.
- Alembic migrations.
- Terraform and Ansible configuration.
- Existing tests and documentation.

Identify what can be reused, what requires modification, what is missing, and what is genuinely redundant.

Do not remove useful implementations solely because the primary product direction has changed.

## 4. Preserve architectural foundations

Preserve the following architecture:

- Python modular monolith.
- Identity and Hub bounded contexts.
- Domain-driven design.
- Clean architectural dependencies.
- CQRS.
- Decorator-based mediator.
- Automatic handler discovery.
- Dishka dependency injection.
- Facade execution boundaries.
- Centralized OPA authorization.
- SQLAlchemy and PostgreSQL.
- Taskiq and Redis.
- Transactional outbox.
- Explicit transaction ownership.
- Application-owned command, query and result contracts.
- Existing SSE progress mechanisms.
- Domain invariants.
- Durable operation execution.

Do not introduce:

- Microservices.
- Kubernetes.
- Event sourcing.
- A generic workflow engine.
- Additional messaging infrastructure.
- Generic repository frameworks.
- Speculative plugin systems.
- A new architecture merely to replace working code.

## 5. Establish the business capability structure

Organize Hub around the following business capabilities:

### Organizations

Customer ownership, organization membership, tenant isolation, and organization-level administration.

### Projects

Software systems, project ownership, project membership, and configuration.

### Integrations

GitHub connections, source repositories, repository permissions, source-code import, and external source-control management.

### Services

Independently deployable application components, source associations, build configuration, runtime requirements, and dependencies.

### Environments

Persistent development and production environments, temporary preview instances, deployment policies, environment configuration, and lifecycle.

### Infrastructure

Customer-owned servers, infrastructure connections, verified targets, hosting blueprints, server configuration, and future Terraform-managed stacks.

### Delivery

Builds, immutable artifacts, CI/CD workflows, deployment history, release promotion, health verification, and logs.

### Resources

Databases, temporary virtual machines, temporary infrastructure, resource leases, quotas, and durable provisioning operations.

These are business capabilities inside Hub, not automatically independent bounded contexts.

Do not create a facade, mediator, or transaction system for each capability.

## 6. Introduce organization ownership and multi-tenancy

The current architecture primarily establishes project-level ownership.

Introduce an Organization domain concept representing an independent customer or development team.

An organization should support:

- Unique identity.
- Name.
- Membership.
- Organization administration.
- Lifecycle status.
- Ownership of projects.
- Ownership of infrastructure connections.
- Ownership of infrastructure targets.
- Organization-level policies and limits.

An individual developer may own a personal organization containing only themselves.

Small teams should be able to invite additional users.

Establish an initial organization role model, preferably owner, administrator and member, while preserving existing project roles and repository permissions.

Do not automatically grant unrestricted access to every project through ordinary organization membership.

### Tenant isolation

Every customer-owned project must belong to exactly one organization.

Ensure tenant isolation across:

- Projects.
- Services.
- Repositories.
- Environment configuration.
- Provider credentials.
- Infrastructure targets.
- Resource requests.
- Builds and artifacts.
- Deployments.
- Worker execution.
- Logs.
- SSE streams.
- Webhooks.
- Idempotency records.

Do not trust an organization identifier merely because it was supplied through an API request or task message.

Resolve ownership from authoritative persisted relationships and enforce authorization through the existing facade and OPA mechanisms.

Use appropriate foreign keys, composite constraints, scoped uniqueness, and query restrictions.

Organization ownership must not exist only as an additional API field.

### Migration

Migrate existing projects into an explicitly configured legacy organization.

Preserve their identities, membership, repositories, credentials, resources, and deployment history.

Review globally unique project and team names. Scope uniqueness appropriately for independent customers.

Do not reset the database.

## 7. Implement invitation-only onboarding

The initial product must be multi-tenant but invitation-only.

Reuse the existing Identity implementation, including:

- User creation.
- Account activation.
- Password setup.
- Authentication.
- Sessions.
- Account deactivation.

Introduce organization invitations and controlled beta admission.

Distinguish between platform invitations granting access to the beta and organization invitations granting membership in an existing customer organization.

Do not introduce unrestricted public registration or unrestricted compute access.

The initial organization owner and project administrator should be established atomically during creation where appropriate.

Prevent organizations and initialized projects from losing their last required administrator or owner.

Preserve existing account-deactivation consistency protections.

## 8. Clarify Project, Repository, Service and Environment

The domain must distinguish the following concepts:

Project:

A complete software system belonging to an organization.

Repository:

An authorized location of application source code.

Service:

An independently deployable application component.

Environment:

A persistent or temporary destination where services and their dependencies run.

Deployment:

A particular service artifact deployed into an environment.

Resource:

Infrastructure or a dependency required by a service or environment.

For example:

```text
Organization
└── E-Commerce Project
    ├── Repositories
    │   ├── backend
    │   └── frontend
    ├── Services
    │   ├── Backend API
    │   └── Frontend
    └── Environments
        ├── Development
        │   ├── Backend deployment
        │   ├── Frontend deployment
        │   └── PostgreSQL
        └── Production
            ├── Backend deployment
            ├── Frontend deployment
            └── PostgreSQL
```

This is a logical ownership structure, not aggregate containment.

Do not create one enormous Project aggregate containing every repository, service, environment, deployment, and infrastructure resource.

Use independently managed consistency boundaries and identity references.

## 9. Adapt the existing Project aggregate

Preserve the improvements already made to Project.

Keep:

- Project identity validation.
- Configuration invariants.
- Environment uniqueness.
- Configuration identity preservation.
- Membership policies.
- Idempotent registration behavior.

Introduce organization ownership.

Adapt project creation from an internal operator-controlled action into an authorized customer-facing use case.

Review the existing team ownership concept.

Retain Team only if it represents a meaningful grouping within an organization. Do not retain duplicate ownership abstractions merely for backward compatibility.

Distinguish project registration from complete hosting setup.

A project may exist before its repository, services, infrastructure, and deployment configuration are ready.

Do not overload the Project configuration flag with every onboarding and deployment lifecycle state.

## 10. Introduce Service as a meaningful domain concept

A project may contain multiple repositories and multiple deployable services.

A repository may contain more than one service, particularly in a monorepo.

Introduce a Service domain model that owns the stable configuration of a deployable application component.

Potential state includes:

- Service identity.
- Project identity.
- Source repository identity.
- Service name.
- Application runtime.
- Dockerfile location.
- Build context.
- Application port.
- Health-check configuration.
- Resource requirements.
- Dependency requirements.
- Runtime configuration references.

Reuse the existing DeploymentSpecification, ApplicationResources, ApplicationHealthCheck, DatabaseDependency, SourceRevision and related value objects.

Do not create another nearly identical specification hierarchy.

Distinguish stable service configuration from an immutable configuration snapshot accepted for a particular build or deployment.

Enforce:

- The source repository belongs to the owning project.
- Service names are unique within their intended scope.
- Build paths are safe repository-relative paths.
- Application ports and resource requirements are valid.
- Dependencies are supported.
- Environment-specific configuration cannot escape project ownership.
- Historical builds and deployments remain associated with their accepted configuration revision.

Initially, support multiple services in the domain and API, while the first complete hosting blueprint may deploy a single FastAPI service.

## 11. Redesign environment lifetime policies

The current implementation is primarily designed for temporary development resources and preview environments.

Inspect:

```text
hub/domain/projects/environment.py
hub/domain/environments/instance.py
hub/domain/resources/resource.py
hub/domain/resources/lease.py
```

Currently, resource leases and environment expiration are mandatory.

This is incompatible with persistent production hosting.

Introduce explicit lifetime semantics for:

### Persistent environments

- Development.
- Staging, when supported.
- Production.
- No automatic expiration.
- Persistent application data.
- Controlled deployment updates.
- Explicit destructive-action approval.

### Ephemeral environments

- Pull request previews.
- Temporary testing environments.
- Mandatory expiration.
- Lease and capacity restrictions.
- Coordinated automatic cleanup.

Retain ResourceLease for temporary resources.

Do not implement persistence by assigning an extremely large artificial lease duration.

Preserve the existing EnvironmentInstance behavior for previews where practical.

Consider extending the existing Environment concept for persistent hosting rather than forcing preview-specific state into production environments.

A persistent environment must support multiple sequential deployments while retaining its server, database, domain, and stable service identities.

Production databases must never be automatically deleted because:

- A deployment fails.
- An application is updated.
- A preview expires.
- A customer disconnects Ownlayer.
- A subscription or platform membership ends.

Review every expiration, reconciliation, cleanup, and deletion path to ensure persistent resources cannot enter preview cleanup accidentally.

## 12. Restructure infrastructure target ownership

Inspect:

```text
hub/domain/resources/target.py
hub/application/resources/catalog.py
hub/module.py
hub/infra/worker_provider.py
src/backend_settings.py
```

The existing infrastructure targets and provider credentials are primarily defined through global BackendSettings.

Preserve InfrastructureTarget capability and capacity validation.

However, make customer-specific infrastructure dynamically registered and persisted.

Distinguish:

### Infrastructure connection

Authorization to communicate with a customer-owned infrastructure provider.

### Infrastructure target

A verified server or execution destination.

### Infrastructure stack

Infrastructure managed through Terraform, introduced when cloud provisioning is implemented.

For the initial product, prioritize registered existing VPS instances.

A registered target should contain appropriate information such as:

- Target identity.
- Organization ownership.
- Name.
- Target type.
- Supported capabilities.
- Verification status.
- Connection configuration reference.
- Credential reference.
- Available capacity.
- Last verified timestamp.
- Operational status.

Do not store raw passwords, SSH private keys, provider tokens, or other sensitive values inside ordinary public domain representations.

Global settings should configure Ownlayer's own runtime and platform-operated capabilities.

Customer infrastructure configuration must not require changing environment variables or restarting Hub.

Existing operator-configured targets may remain as a controlled legacy or optional managed-development capability.

Do not expose them automatically to every beta customer.

## 13. Implement existing VPS onboarding

The initial infrastructure workflow must allow a customer to register an existing Linux VPS.

Implement use cases for:

- Registering a server.
- Verifying its identity and connectivity.
- Inspecting supported operating-system information.
- Checking available CPU, memory, storage, and runtime prerequisites.
- Configuring an approved deployment runtime.
- Reading server status.
- Revalidating connectivity.
- Disconnecting management access.

Use secure SSH communication initially.

Require host-key verification. Do not disable SSH host authentication.

Prefer dedicated scoped management credentials rather than root passwords.

Treat user-supplied server addresses as untrusted network destinations.

Prevent SSRF and unauthorized access to:

- The Hub control plane.
- Cloud metadata services.
- Internal platform services.
- Other customers' infrastructure.
- Unauthorized private network destinations.

Only allow verified, explicitly registered management endpoints through controlled execution infrastructure.

Support private customer networks later through an explicitly designed secure connection mechanism.

Do not implement a general-purpose remote shell exposed through the public API.

## 14. Introduce approved hosting blueprints

A HostingBlueprint describes a supported application deployment architecture.

Initially, implement one versioned blueprint:

`fastapi-vps-postgresql`

The blueprint should support:

- Existing Dockerized FastAPI source code.
- PostgreSQL.
- Docker Compose.
- HTTPS reverse proxy.
- Separate development and production configurations.
- Persistent database storage.
- Health verification.
- Backup configuration.
- GitHub Actions delivery.

Use maintained, version-controlled templates.

Do not generate arbitrary infrastructure or shell code through AI.

Do not introduce a marketplace, graphical infrastructure designer, or complicated template execution engine.

A blueprint does not need its own persistence repository if version-controlled definitions are sufficient.

Record the accepted blueprint version and validated customer parameters.

Generated configuration must be reproducible and inspectable.

## 15. Source control through GitHub App

Ownlayer supports GitHub App installation authorization as its only persistent source-control
connection. Customers start from a project administrator session, install the Ownlayer App, and
complete GitHub user authorization through the official interface. The API binds single-use state
to the Ownlayer user, browser session, and project; uses PKCE; verifies the installation and the
GitHub user's access to it; and stores only verified account and installation identifiers.
Temporary user tokens are never persisted; persistent connections use GitHub App authorization only.

The implementation lives under `src/hub/application/source_control/`,
`src/hub/domain/source_control/`, `src/hub/infra/source_control/github/`, and
`src/api/hub/source_control/`. Installation tokens are used for repository discovery, source
retrieval, repository creation, pull requests, workflow operations, and deployment configuration.
GitHub permissions remain the final authority; repository creation requires the appropriate App
permission. Existing repository configuration is proposed on a branch and pull request for customer
review. Ownlayer does not automatically merge customer changes or alter branch protections.

Localhost HTTP callbacks are allowed only for local and test settings. Production callbacks and
frontend origins require HTTPS and secure browser cookies. See
[`github-app-local-development.md`](infrastructure/github-app-local-development.md) for App
registration and end-to-end testing steps.

## 16. Support local source-code import

Customers may already have an application on their computer without a GitHub repository.

Support importing an existing local project into a newly created private GitHub repository owned by the customer.

For the first version, use a controlled source archive upload or another simple, explicitly authorized import mechanism.

Validate:

- Upload size.
- Expanded archive size.
- File count.
- File paths.
- Archive format.
- Symbolic links and special files.
- Repository destination.
- Customer authorization.

Prevent archive traversal and extraction outside the isolated workspace.

Identify potentially sensitive files such as environment files, private keys, credentials, database dumps, and unnecessary local development artifacts.

Present an import review before publishing.

Do not claim automatic secret detection is complete or sufficient by itself.

Do not execute imported application code inside the Hub control plane.

Delete temporary source archives and workspaces according to an explicit retention policy.

Repository creation and source publication must be independently recoverable and idempotent where possible.

## 17. Implement guided project onboarding

Introduce a durable ProjectOnboarding workflow.

It coordinates existing and new domain capabilities.

The user experience should follow:

1. Create project.
2. Connect or import source code.
3. Register deployable services.
4. Register infrastructure targets.
5. Select hosting blueprint.
6. Configure environments.
7. Generate deployment configuration.
8. Review proposed changes.
9. Approve execution.
10. Prepare infrastructure.
11. Configure delivery.
12. Execute initial deployment.
13. Verify application health.
14. Mark onboarding complete.

Persist the onboarding state and execution progress.

Suggested stages include:

```text
DRAFT
AWAITING_SOURCE
AWAITING_INFRASTRUCTURE
AWAITING_CONFIGURATION_APPROVAL
PREPARING_INFRASTRUCTURE
CONFIGURING_DELIVERY
DEPLOYING
VERIFYING
COMPLETED
FAILED
CANCELLED
```

Treat this as an illustrative lifecycle, not a mandatory enum.

Choose a state model that reflects actual supported transitions.

The onboarding workflow must not become one giant aggregate responsible for all underlying business objects.

It should coordinate independently managed projects, services, infrastructure targets, environments, builds, and deployments.

Support resumption after interrupted execution.

External approval steps must release workers rather than block them indefinitely.

## 18. Generate customer-owned deployment configuration

The initial blueprint should produce only the files necessary to deploy the selected application reliably.

A possible repository structure is:

```text
customer-repository/
├── .github/
│   └── workflows/
│       ├── ci.yml
│       ├── build.yml
│       └── deploy.yml
├── deployment/
│   ├── compose.yaml
│   ├── compose.dev.yaml
│   ├── compose.prod.yaml
│   └── reverse-proxy/
├── Dockerfile
├── .env.example
├── hub.yaml
├── src/
└── tests/
```

Reuse compatible existing files.

Do not generate files merely to enforce a preferred directory structure.

A small versioned `hub.yaml` may describe the intended service, build configuration, runtime, dependencies, and environments.

Keep it declarative and narrowly scoped.

Do not place actual credentials, sensitive connection strings, private keys, or Terraform state inside generated repository files.

Generated configurations should remain understandable and executable by the customer without Ownlayer.

Avoid proprietary deployment mechanisms that prevent customer independence.

## 19. Introduce controlled server configuration with Ansible

Reuse relevant patterns from:

```text
infrastructure/ansible/hosting/
infrastructure/ansible/requirements.yml
infrastructure/scripts/
```

The existing Ansible roles primarily configure Ownlayer's own hosting infrastructure.

Do not directly apply them to customer servers without review.

Separate platform infrastructure automation from customer workload infrastructure automation.

Introduce reusable customer-hosting roles or playbooks for:

- Supported operating-system preparation.
- Required system packages.
- Dedicated deployment identity.
- Docker Engine and Compose.
- Firewall configuration.
- Reverse proxy configuration.
- Application directories.
- Persistent storage.
- Secure runtime configuration.
- Backup scheduling.

Execution should be idempotent.

Do not run arbitrary customer-supplied Ansible playbooks during the initial beta.

Use approved versioned playbooks and validate inventory values.

Detect existing services and configuration before changing the server.

Do not silently remove, replace, or adopt unrelated customer workloads.

Abort when safe ownership or compatibility cannot be established.

Run Ansible through isolated execution infrastructure with operation-specific credentials, timeouts, redacted logs, and recovery behavior.

## 20. Adopt GitHub Actions as the default delivery mechanism

The default production delivery workflow must run through customer-owned GitHub Actions.

The existing Hub-managed BuildKit and Docker deployment implementations remain available as optional execution capabilities.

Introduce an explicit execution strategy for builds and deployments.

Conceptually:

```text
GITHUB_ACTIONS
HUB_MANAGED
```

Use existing Build, Artifact and Deployment concepts where their semantics remain valid.

Do not create completely parallel domain hierarchies merely because execution providers differ.

### Standard delivery workflow

1. Receive an approved source revision.
2. Run application tests.
3. Build the container image.
4. Publish the image into a customer-owned registry.
5. Record the immutable image digest.
6. Deploy the approved artifact to development.
7. Verify application health.
8. Approve production promotion.
9. Deploy the same immutable artifact into production.
10. Verify the production outcome.

Do not rebuild a different image during production promotion.

Initially, prefer GHCR for the standard GitHub workflow.

Keep registry-specific authentication and configuration outside the domain.

The deployment must remain functional independently of Hub.

### Hub responsibilities

Hub should:

- Generate and configure workflows.
- Dispatch authorized operations.
- Monitor external workflow execution.
- Correlate workflow runs with durable internal requests.
- Retrieve build and deployment logs.
- Record verified artifact and deployment outcomes.
- Present operational status.

Hub must not report a successful deployment merely because GitHub accepted a workflow-dispatch request.

Use authoritative provider observations and health verification.

Handle duplicate dispatches, ambiguous responses, signed webhooks, missed events, and polling-based reconciliation.

Do not implement a second competing deployment pipeline inside Hub for the same accepted operation.

## 21. Adapt the existing Build and Deployment aggregates

Inspect and preserve:

```text
hub/domain/delivery/build.py
hub/domain/delivery/artifact.py
hub/domain/delivery/deployment.py
hub/domain/delivery/source_revision.py
hub/domain/delivery/specification.py
```

These models already contain meaningful behavior and should not be discarded.

Preserve:

- Immutable source revisions.
- Valid build configuration.
- Artifact digest validation.
- Claim ownership.
- Generation fencing.
- Retry policies.
- Health verification.
- Endpoint validation.
- Cleanup semantics.

Extend them where required to support externally executed GitHub Actions builds and deployments.

Distinguish:

- Hub-managed execution claims.
- External workflow execution references.
- Verified external execution outcomes.

Do not force long-lived external workflows to maintain a continuously active Hub worker claim.

The durable internal operation should persist its external reference and release its worker until the next observation becomes due.

For persistent deployments, introduce an explicit active release association between a service and its environment.

A failed candidate deployment must not silently overwrite the recorded active healthy release.

Do not claim automatic rollback is possible unless the previous artifact, runtime configuration, and database migration state permit it.

## 22. Preserve temporary development capabilities

Retain the existing implementations for:

- Temporary PostgreSQL provisioning.
- Temporary virtual machines.
- Remote Docker execution.
- Hub-managed image builds.
- Managed preview deployments.
- Pull request environments.
- Resource leases.
- Expiration.
- Provider reconciliation.
- Automatic cleanup.

These become additional development capabilities within Ownlayer rather than its primary hosting model.

Keep the existing AWS EC2 and RDS adapters, but do not enable them automatically for customers.

Customer-owned persistent hosting and temporary platform-managed provisioning must have explicitly different lifecycle and authorization policies.

Do not allow preview cleanup to destroy persistent customer infrastructure.

Do not delete existing adapters, tests, or working domain behavior simply to simplify the initial product navigation.

## 23. Preserve the asynchronous execution architecture

Reuse the current outbox and worker boundaries:

```text
src/shared/outbox/
src/shared/taskiq/publisher.py
src/hub/application/messages/
src/worker/relay.py
src/worker/subscribers/
```

And the existing application worker patterns.

The execution architecture should remain:

```text
Application command
    ↓
Atomic PostgreSQL transaction
    ├── Domain state
    ├── Durable operation
    └── Outbox message
    ↓
Outbox relay
    ↓
Redis / Taskiq
    ↓
Worker subscriber
    ↓
Application orchestration
    ↓
Provider adapter
    ↓
External system
    ↓
Verified result
    ↓
Domain transition + persistence + next outbox message
```

Introduce only the new asynchronous capabilities required by onboarding and persistent hosting:

- Repository setup.
- Source import.
- Configuration generation and publication.
- Infrastructure verification.
- Server configuration.
- Delivery configuration.
- Deployment initiation.
- Deployment observation.
- Health verification.

Reuse existing execution mechanics without introducing a universal operation class containing unrelated state.

Initially, tasks may execute in the same Taskiq runtime, with appropriately restricted execution infrastructure for privileged external operations.

## 24. Define external worker communication

Each Taskiq task must receive minimal durable identifiers.

For example:

```json
{
  "operation_id": "uuid"
}
```

Workers must load authoritative state, including:

- Organization ownership.
- Project ownership.
- Accepted configuration revision.
- Infrastructure target.
- Execution strategy.
- Credential reference.
- Current operation state.

Do not put credentials, source archives, complete deployment configurations, or authorization facts in broker messages.

### Transactional preparation

- Load the operation.
- Acquire required locks.
- Verify tenant ownership.
- Verify current execution eligibility.
- Claim the operation.
- Validate generation and configuration revision.
- Persist the execution claim.
- Commit.

### External execution

Invoke the appropriate adapter:

| Operation | External system |
| --- | --- |
| Create repository | GitHub API |
| Import source | GitHub API or authorized Git transport |
| Publish configuration | GitHub API |
| Verify VPS | Controlled SSH |
| Configure server | Isolated Ansible runner |
| Build application | GitHub Actions by default |
| Deploy application | Generated delivery workflow |
| Observe deployment | GitHub API and verified health endpoint |
| Managed preview | Existing BuildKit and Docker adapters |
| Future cloud provisioning | Isolated Terraform runner |

External calls must occur outside active database state-update transactions.

Resolve customer-specific credentials only when required.

### Transactional result processing

- Reload authoritative state.
- Verify claim ownership and generation.
- Validate the observed result.
- Invoke domain behavior.
- Persist state changes.
- Persist provider references.
- Enqueue subsequent operations atomically.
- Commit.

Preserve existing short transaction boundaries and Dishka dependency lifetimes.

## 25. Handle retries, recovery, and customer-owned infrastructure

External side effects cannot be rolled back through PostgreSQL transactions.

Preserve:

- Stable operation identities.
- Idempotency.
- Claim tokens.
- Claim expiration.
- Generation fencing.
- Bounded retries.
- Provider-side ownership verification.
- Reconciliation.
- Durable recovery.

Handle the scenario where an external action succeeds but the worker crashes before persisting its outcome.

For example:

- GitHub repository created but response lost.
- Configuration branch published before worker failure.
- Ansible partially configured a server.
- GitHub workflow dispatched before acknowledgement.
- Container deployed before status persistence.

Recover existing state rather than blindly duplicate external effects.

Customer-owned infrastructure requires particularly careful failure handling.

Distinguish:

- Resources created by Hub.
- Existing resources explicitly adopted by Hub.
- Customer-owned resources that Hub merely references.
- Resources managed by external delivery pipelines.

An onboarding failure must not automatically destroy existing customer servers, repositories, or databases.

Cleanup may remove only explicitly owned temporary artifacts and resources when authorized.

Persist unresolved operations for manual investigation when safe automatic recovery is not possible.

## 26. Prepare for future Terraform integration

Terraform-based cloud provisioning is a later implementation phase.

Initially, support existing VPS instances without requiring Terraform.

When introducing Terraform, use a separate infrastructure capability with meaningful concepts such as:

- InfrastructureStack.
- InfrastructurePlan.
- InfrastructureRun.
- ConfigurationRevision.

The required workflow is:

```text
Generate configuration
    ↓
Terraform plan
    ↓
Policy validation
    ↓
Customer approval
    ↓
Apply approved plan
    ↓
Verify infrastructure
```

Enforce:

- Exact approved configuration revision.
- Plan identity and integrity.
- Appropriate expiration and invalidation of approved plans.
- State locking.
- Customer-specific provider credentials.
- Explicit destructive-change approval.
- Verified resource ownership.
- Explicit infrastructure adoption and import.
- Recoverable execution.

Terraform state should preferably reside in a customer-owned remote state backend.

Do not store sensitive state or plan files in ordinary application repositories.

Do not allow arbitrary customer-provided Terraform configuration to execute against the Hub control plane.

Do not let Terraform and direct provider adapters independently manage the same infrastructure resources.

Preserve the existing Terraform configuration used to host Ownlayer.

Extract reusable patterns later without conflating platform infrastructure and customer infrastructure.

Do not implement AWS and Azure support merely to produce placeholder interfaces.

## 27. Security and credential architecture

Extend the existing credential mechanisms rather than introduce unnecessary secret-management abstractions.

Support secure credential references for:

- GitHub authorization.
- SSH management.
- Registry access.
- Deployment environments.
- Future cloud provider connections.

Requirements:

- Encrypt sensitive stored credentials.
- Separate credentials by organization and environment.
- Resolve credentials only for authorized operations.
- Prefer temporary or scoped credentials where supported.
- Redact logs, errors, and object representations.
- Never expose secrets through task messages or API responses.
- Support revocation and credential rotation.
- Verify remote host identity.
- Restrict execution-network access.
- Isolate privileged infrastructure automation from the control plane.

Protect production deployment workflows from untrusted pull request code.

Do not run general-purpose self-hosted GitHub runners on production servers.

Use GitHub-hosted CI execution with a narrowly scoped deployment mechanism.

Treat Docker administrative access as highly privileged.

Do not expose raw Docker daemon access or unrestricted remote commands to customers.

## 28. Extend centralized authorization

Preserve OPA and the existing facade authorization boundary.

Add policies for:

- Organization administration.
- Organization invitations.
- Customer project creation.
- Service management.
- GitHub connection administration.
- Repository creation and source import.
- Infrastructure target registration.
- Infrastructure configuration approval.
- Blueprint selection.
- Environment administration.
- Production release approval.
- Deployment cancellation.
- Credential management.
- Infrastructure disconnection.
- Destructive operations.
- Logs and progress access.

Keep authorization separate from domain invariants.

Authorization determines whether an actor may request an action.

Domain behavior determines whether the action is valid for the current business state.

Infrastructure locking and constraints make both reliable under concurrency.

Workers must not trust stale authorization facts embedded in queued messages.

Define which accepted operations may continue after permission changes and which require reauthorization before privileged effects.

Fail closed on tenant ownership mismatches.

## 29. Review repository and persistence responsibilities

Preserve the application-layer ownership conventions already introduced.

Commands and queries own their result contracts.

Do not reintroduce redundant projection classes or result inheritance hierarchies.

Repositories should retrieve and persist domain state, perform efficient queries, enforce locking, and provide authoritative policy facts.

Do not move onboarding, deployment, or infrastructure business workflows into repositories.

Review the existing execution components:

```text
src/hub/infra/persistence/execution/provisioning.py
src/hub/application/resources/provisioning.py
src/hub/infra/worker_provider.py
src/worker/composition.py
```

Do not extend these files into universal execution mechanisms.

Keep infrastructure configuration, repository onboarding, resource execution, builds, and deployment orchestration cohesive.

Reuse proven transaction and claim mechanisms.

Extract shared behavior only when actual duplication justifies it.

Do not create a repository for every entity, value object, or database table.

## 30. Proposed domain organization

Use the following as a starting point:

```text
src/hub/domain/
├── organizations/
├── projects/
├── integrations/
├── services/
├── environments/
├── infrastructure/
├── delivery/
└── resources/
```

Potential detailed organization:

```text
domain/
├── organizations/
│   ├── organization.py
│   ├── membership.py
│   └── invitation.py
├── projects/
│   ├── project.py
│   └── membership.py
├── integrations/
│   ├── integration.py
│   ├── repository.py
│   └── access.py
├── services/
│   └── service.py
├── environments/
│   ├── environment.py
│   └── instance.py
├── infrastructure/
│   ├── connection.py
│   ├── target.py
│   └── blueprint.py
├── delivery/
│   ├── build.py
│   ├── artifact.py
│   ├── deployment.py
│   ├── specification.py
│   └── source_revision.py
└── resources/
    ├── resource.py
    ├── operation.py
    ├── specification.py
    ├── capacity.py
    ├── lease.py
    └── idempotency.py
```

This is an illustrative responsibility structure, not a mandatory list of files.

Terraform stack models should be introduced when their implementation phase begins.

Avoid empty packages and speculative domain classes.

## 31. Proposed application and infrastructure organization

Keep the existing use-case-oriented application organization.

```text
src/hub/
├── application/
│   ├── organizations/
│   ├── projects/
│   ├── integrations/
│   ├── services/
│   ├── environments/
│   ├── infrastructure/
│   ├── onboarding/
│   ├── delivery/
│   ├── resources/
│   ├── interfaces/
│   └── shared/
├── domain/
├── infra/
│   ├── persistence/
│   ├── integrations/
│   ├── hosting/
│   ├── delivery/
│   ├── provisioning/
│   ├── security/
│   └── observability/
├── contracts.py
└── module.py
```

Group code by business ownership and cohesive infrastructure responsibilities.

Do not reorganize working files solely to match this proposed tree.

Retain current provider locations where their ownership is already clear.

Keep the shared interfaces directory focused on actual dependency contracts.

## 32. API requirements for the new frontend

Introduce or adapt API contracts to support:

- Organization creation and selection.
- Organization invitations.
- Customer-owned project creation.
- GitHub connection management.
- Repository creation and import.
- Service registration and configuration.
- Infrastructure target registration and verification.
- Hosting blueprint selection.
- Onboarding drafts.
- Configuration review and approval.
- Onboarding execution.
- Onboarding progress.
- Environment details.
- Build and deployment history.
- Service health.
- Infrastructure status.
- Management disconnection and handover.

Use existing CQRS and facade conventions.

Preserve useful existing APIs for temporary resources, previews, GitHub workflows, and managed delivery.

Expose a clear frontend-facing project summary rather than requiring the frontend to reconstruct the entire project state through numerous unrelated requests.

Update OpenAPI documentation and relevant frontend integration contracts.

Do not redesign the separate frontend repository as part of this backend refactoring unless explicitly requested.

## 33. First complete vertical slice

The first production-oriented feature must be:

Deploy an existing Dockerized FastAPI application with PostgreSQL to customer-owned development and production VPS instances.

The customer should be able to:

1. Accept a beta invitation.
2. Create an organization.
3. Create a project.
4. Connect an existing GitHub repository or import source into a new private repository.
5. Register a FastAPI service.
6. Register development and production VPS instances.
7. Verify infrastructure connectivity.
8. Select the FastAPI VPS PostgreSQL blueprint.
9. Configure domains, runtime settings, and secrets.
10. Review generated configuration.
11. Approve and merge the configuration pull request.
12. Configure the servers.
13. Execute the development deployment.
14. Verify application and database readiness.
15. Promote the approved artifact to production.
16. Monitor deployment status and logs.
17. Retain the resulting deployment configuration independently of Hub.

Use two VPS instances for the initial reference architecture.

Do not imply that separate Docker Compose projects on one VPS provide equivalent isolation.

Use independent PostgreSQL instances, volumes, credentials, and network configuration.

Keep PostgreSQL ports private.

Configure HTTPS through an approved reverse proxy and verified customer DNS.

Define explicit handling for database migrations, backup and restoration, application health checks, failed releases, and safe rollback.

The initial deployment may have brief application downtime. Do not claim high availability or zero-downtime deployments without implementing and verifying them.

## 34. Customer handover and disconnection

Customer independence is an explicit product requirement.

Support disconnecting Ownlayer management without automatically destroying the customer's application.

Document and expose:

- Customer repository ownership.
- Generated configuration.
- Infrastructure references.
- Active deployment information.
- Deployment instructions.
- Backup and restoration procedures.
- Credential ownership.
- Management-access revocation.

The generated GitHub Actions pipeline should remain executable without contacting Ownlayer.

If any management credential or service is required after handover, disclose that dependency and provide a migration or replacement procedure.

Distinguish disconnecting management from explicitly destroying infrastructure.

Destructive operations must require separate authorization.

## 35. Implementation phases and scope control

Implement incrementally.

Do not perform all phases as one uncontrolled repository rewrite.

### Phase 1 — Customer ownership

- Introduce Organization.
- Implement invitation-only onboarding.
- Establish tenant-scoped project ownership.
- Migrate existing state.
- Update OPA and authorization facts.
- Preserve current functionality.

### Phase 2 — Service and environment model

- Introduce deployable Service.
- Reuse existing deployment specifications.
- Establish persistent hosting environment semantics.
- Preserve existing preview behavior.
- Prevent accidental persistent-resource expiration.

### Phase 3 — Customer-owned infrastructure

- Adapt InfrastructureTarget ownership.
- Implement VPS registration.
- Implement secure SSH verification.
- Introduce customer-specific credential resolution.
- Establish controlled server configuration.

### Phase 4 — GitHub and project onboarding

- Extend repository creation and source import.
- Introduce hosting blueprints.
- Generate configuration.
- Publish configuration pull requests.
- Implement durable onboarding progress.

### Phase 5 — Persistent application delivery

- Configure customer-owned GitHub Actions.
- Implement external build and deployment observation.
- Deploy the FastAPI PostgreSQL reference application.
- Support development and production promotion.
- Verify health and operational behavior.

### Phase 6 — Customer handover and operational management

- Implement management disconnection.
- Complete backup and restoration procedures.
- Provide deployment history and operational visibility.
- Verify customer independence.

### Phase 7 — Terraform and cloud expansion

Only after the VPS workflow is reliable:

- Introduce InfrastructureStack and InfrastructureRun.
- Implement approved Terraform planning and execution.
- Add the first customer-owned cloud provider.
- Expand supported blueprints based on demonstrated requirements.

Do not implement later phases merely to create placeholder infrastructure.

At each phase, verify existing behavior before continuing.

## 36. Testing requirements

Preserve the existing test suite and add focused tests for new business behavior.

### Domain tests

Cover:

- Organization ownership.
- Organization administrator retention.
- Project tenant ownership.
- Service and repository consistency.
- Environment lifetime policies.
- Persistent-resource protection.
- Infrastructure target eligibility.
- Configuration revision consistency.
- Build and artifact behavior.
- Deployment promotion.
- Onboarding state transitions.

### PostgreSQL integration tests

Cover:

- Cross-tenant query isolation.
- Concurrent invitation acceptance.
- Atomic organization and project creation.
- Membership and ownership changes.
- Operation claiming.
- Idempotency.
- Concurrent deployment changes.
- Transactional outbox.
- Migration of existing projects.
- Protection against accidental persistent-resource cleanup.

### Provider and worker tests

Cover:

- Repository creation.
- Source import validation.
- Configuration publication.
- Ambiguous GitHub API outcomes.
- Duplicate workflow dispatch.
- Signed webhook verification.
- Invalid SSH host identity.
- Unauthorized network destinations.
- Ansible partial failure and recovery.
- Credential isolation.
- External execution timeouts.
- Stale worker observations.
- Worker termination after external effects.
- Failed deployment and recovery.

### End-to-end acceptance

Verify the complete workflow:

```text
Invitation
→ Organization
→ Project
→ Repository
→ Service
→ VPS registration
→ Configuration approval
→ Server preparation
→ Development deployment
→ Production promotion
→ Health verification
→ Independent customer operation
```

Use a dedicated non-production test environment.

Do not perform real infrastructure changes without explicitly authorized test targets and credentials.

Run applicable existing checks, including pytest, Ruff, mypy, OPA tests, PostgreSQL integration tests, and packaged-stack acceptance tests.

Clearly distinguish mocked, locally integrated, remotely integrated, and live acceptance results.

Do not claim production readiness based solely on mocked providers.

## 37. Migration and compatibility

Use Alembic migrations for persistence changes.

Preserve:

- Users and sessions.
- Project and environment identities.
- Existing memberships.
- Repository connections.
- Provider credentials.
- Temporary resource state.
- Existing build artifacts.
- Deployment history.
- Operation history.
- Outbox messages.
- Idempotency records.

Migrate legacy operator-managed resources into explicitly scoped ownership.

Ensure existing queued operations cannot accidentally resolve credentials or targets belonging to another customer.

Document any controlled draining or migration requirements for in-flight operations.

Do not silently reinterpret existing temporary resources as persistent infrastructure.

Maintain existing API contracts where practical.

Introduce versioned or documented breaking changes only where required by the new product model.

## 38. Documentation

Update architecture documentation and editable Mermaid diagrams.

Document:

- Product scope.
- Tenant ownership.
- Domain consistency boundaries.
- Project, repository, service and environment relationships.
- Persistent and ephemeral lifetime policies.
- Customer infrastructure registration.
- Project onboarding.
- GitHub integration.
- Configuration generation.
- Worker and outbox execution.
- External provider communication.
- Default GitHub Actions delivery.
- Optional Hub-managed execution.
- Security and credential boundaries.
- Server configuration.
- Infrastructure ownership and disconnection.
- Future Terraform integration.
- Actual implemented capabilities and known limitations.

Remove obsolete diagrams and documentation that contradict the implementation.

Do not describe planned capabilities as already implemented.

## 39. Final implementation instructions

Implement the transformation directly in the repository.

Begin with a concise repository assessment and phased implementation plan.

Do not stop at architecture diagrams, interface definitions, or placeholder classes.

Prioritize existing implementations and established domain behavior.

Avoid repeated wholesale refactoring.

Every new abstraction must solve an actual requirement.

Every new capability must have clear ownership, meaningful invariants, appropriate authorization, and verification.

For each completed phase, report:

- Implemented functionality.
- Existing code reused.
- Domain changes.
- Repository and execution changes.
- Database migrations.
- Authorization changes.
- Removed redundancy.
- Test results.
- Security considerations.
- Remaining limitations.
- Deviations from the proposed architecture.

Do not invent customer credentials, GitHub permissions, server addresses, registry access, or cloud infrastructure.

When real external infrastructure is unavailable, document the verification blocker and keep unverified capabilities disabled.

The final product must provide a coherent customer onboarding and hosting experience while preserving the valuable engineering foundations already implemented in Ownlayer.
