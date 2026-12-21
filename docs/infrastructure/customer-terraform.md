# Customer-owned AWS Terraform stacks

[Infrastructure documentation](../README.md)

## Runtime and release gate

The optional AWS stack path is disabled by default. `BACKEND_TERRAFORM_EXECUTION_ENABLED` must be explicitly enabled for both the API and `infrastructure-worker`; while disabled, AWS connection and Terraform stack routes are omitted from OpenAPI and the worker does not construct a run processor. Enabling the API alone is not sufficient. The worker validates its Terraform executable and versioned blueprint at startup.

No live AWS account or role was available to verify this integration. Keep the setting disabled until a dedicated non-production AWS account has completed connection verification, plan review, approval, apply, failure recovery, and customer-side cleanup checks. The current unit tests use fake AWS and Terraform boundaries; they do not prove AWS provider behavior or deployed account permissions.

## Ownership and execution

An organization administrator connects a customer IAM role using an external ID and an S3 bucket that remains in that customer's account. The API verifies the assumed role identity and the bucket owner, region, versioning, public access block, and encryption. The worker repeats those checks before each run. Hub stores the role reference and external ID; it does not store long-lived AWS access keys.

Stack creation accepts only the versioned `aws-fastapi-vps-postgresql` blueprint. Its pinned source is `src/worker/templates/terraform/aws-customer-vps/1.0.0/`, owned by the isolated worker runtime rather than platform deployment infrastructure. Customer input is limited to the public SSH key, restricted SSH management CIDR, private VPC CIDR, an allowlisted instance class, and database storage size. Customer-supplied Terraform source is never executed.

A plan request persists a run and outbox message in the API transaction. The isolated infrastructure worker claims the run and commits before contacting AWS or launching Terraform. It uses short-lived credentials obtained by assuming the customer's role, runs only the repository-owned template, and stores the saved plan in the customer's S3 bucket. A sanitized summary and SHA-256 digest are stored in Hub. Approval must name that exact digest and explicitly acknowledge customer cloud charges. Apply downloads the same plan, verifies its digest and customer bucket owner, and runs it without holding a database transaction open.

Recovery uses a new dispatch generation for queued work. An expired apply claim is marked failed and is not automatically repeated because the worker may have completed external changes before it stopped. The customer can request a new plan to observe current state before approving another apply. Stale or expired plans cannot be applied. Plans containing deletion or replacement actions, or resource types outside the fixed blueprint allowlist, are rejected.

## State and secrets

Terraform state uses an organization- and stack-scoped S3 key with the S3 backend lock file. The customer owns and controls the state bucket, version history, access policy, encryption keys, and retention. Before each run, Hub verifies the bucket default encryption and explicitly uploads saved plans with that encryption algorithm and configured KMS key when present. The assumed role must be allowed to use that key. Saved plan files and Terraform state can contain sensitive database values. Terraform generates the database password once per stack and persists it in the customer-owned state; the same value feeds the database and AWS Secrets Manager so later configuration plans do not rotate credentials unexpectedly. Protect the bucket and configure customer-approved retention for saved plans and state versions.

The template enables RDS encryption, private database subnets, backup retention, deletion protection, and Terraform `prevent_destroy` for the database and secret. Hub rejects plan actions that delete or replace resources, and it has no destroy endpoint. This is not a substitute for customer backups and restore testing. Plan approval does not display a cloud price estimate; it only requires explicit acknowledgement that AWS charges will apply.

## Supported scope and limitations

The first template provisions one VPC, one public EC2 host, a private PostgreSQL RDS instance, network rules, and a Secrets Manager entry. It does not configure a DNS name, install the Ownlayer FastAPI application, configure HTTPS, perform database migration, or promote application releases. It is an infrastructure slice, not the completed VPS-based hosting journey. It provides no high availability claim. RDS has AWS-managed backups; EC2 and application data backup/restore remain customer responsibilities.

An organization administrator can stop Hub management of an individual stack with `DELETE /api/v1/organizations/{organization_id}/terraform-stacks/{stack_id}`. This marks the stack disconnected and invalidates queued, planned, or approved runs; it does not destroy any AWS resources or revoke the customer IAM role. Disconnect is rejected while a Terraform plan or apply subprocess is running. The customer can revoke the role trust policy in AWS when Hub should no longer have permission to assume it.

Terraform 1.10.5 is downloaded only by the isolated infrastructure image build and checked against the official published Linux checksums. The AWS provider is pinned to 5.80.0 and the Random provider to 3.6.3 in `.terraform.lock.hcl`; the worker runs `terraform init -lockfile=readonly`, so provider versions do not float during execution. This conservative pinning follows HashiCorp's [HCSEC-2026-64 security bulletin](https://discuss.hashicorp.com/t/hcsec-2026-64-security-update-regarding-hashicorp-ci-systems-updated-december-11-2026/78844), which recommends pinning dependencies and avoiding automated upgrades while its investigation continues.
