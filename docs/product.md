# Product

Ownlayer is a hosting control plane for individual developers and small teams. It helps customers
prepare, deploy, and operate applications on infrastructure they own. Ownlayer does not host
customer applications as a conventional PaaS.

## Ownership

```mermaid
flowchart TB
    Organization["Customer organization"] --> Project["Project"]
    Project --> Repository["Customer GitHub repositories"]
    Project --> Service["Deployable services"]
    Project --> Environment["Development / production / preview"]
    Environment --> Infrastructure["Customer servers and data"]
    Customer["Customer"] --> Workflows["Customer-owned workflows and configuration"]
    Workflows --> Infrastructure
```

Customers retain their repositories, cloud accounts, infrastructure, deployment configuration,
container images, application data, and Terraform state. Generated delivery workflows remain
customer-operated after Ownlayer management is disconnected. Disconnecting management does not
destroy customer infrastructure or data.

## Capabilities

- Invitation-only identity and organization membership with tenant-scoped projects.
- GitHub App authorization and repository access managed within a project.
- Services, persistent environments, preview instances, builds, deployments, and release status.
- Reviewed, versioned FastAPI/PostgreSQL configuration for customer VPS hosting.
- Durable temporary resources and optional customer infrastructure operations.

Customer-owned GitHub Actions are the delivery path for the VPS hosting blueprint. Hub-managed
BuildKit and Docker execution remain optional capabilities. Provider features are independently
configured and disabled unless their required credentials and targets are present.

## Boundaries

- Projects may contain multiple repositories and services; those lifecycles are separate.
- Organization membership does not automatically grant project or repository access.
- Customer infrastructure automation uses versioned Ownlayer assets and does not execute
  customer-supplied Terraform source or arbitrary public API shell commands.
- Product hosting and customer infrastructure provisioning are separate from operating Ownlayer.

See [bounded contexts](architecture/bounded-contexts.md) and [provisioning](infrastructure/provisioning.md).
