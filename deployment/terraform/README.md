# Platform Terraform

Terraform roots here provision Ownlayer platform infrastructure. They do not provision customer
VPS or customer AWS resources; those templates live under `worker/src/worker/templates/`.

Use the [deployment architecture guide](../../docs/infrastructure/deployment.md) for lifecycle
status and apply safeguards. CI runs `terraform fmt -check`, backend-free init, and validation; it
does not plan or apply against an AWS account. Do not commit state, plans, credentials, or private
backend/variable files.
