# Transitional AWS EC2 platform host

This Terraform root retains the existing single-host platform deployment for
state continuity and operator-reviewed transition work. It is legacy/transitional,
not the target AWS-native runtime architecture. CI validates this configuration;
CI and release workflows do not apply it. The local Docker demonstration has no AWS credential
dependency. Terraform creates one Ubuntu host, a VPC/public subnet, HTTPS/HTTP
ingress, optional key-pair/CIDR-restricted SSH, an encrypted root disk, a separate
encrypted persistent Docker data disk, one immutable ECR repository, instance ECR-pull/SSM roles, and narrowly trusted GitHub OIDC publish
and production-deploy roles. The deployment role is retained infrastructure;
there is no active release runner until a deployment flow is separately designed.
It does not open PostgreSQL ports to the Internet. Ansible configures Nginx/TLS
and the host; the platform worker owns per-developer databases. Local environment
secrets remain local and are not synchronized to the server by Ansible.

The `aws-platform` root keeps this host in one Terraform state. Its definitions
are grouped by responsibility: `network.tf`, `compute.tf`, `storage.tf`, and
`iam.tf` retain the existing resource addresses from the former `main.tf`;
`database.tf`, `redis.tf`, and `monitoring.tf` define optional managed services
and host monitoring. Set `enable_managed_services = true` explicitly to request
private RDS PostgreSQL and encrypted, TLS-enabled ElastiCache Redis. The default
false value preserves the legacy single-host PostgreSQL and Redis arrangement.
Do not treat that deployment as the final AWS runtime. Do not copy
credentials into Terraform variables: RDS manages the master password in
Secrets Manager, and application URLs belong in Doppler.

`terraform fmt -check -recursive deployment/terraform` and a backend-free
`terraform init` plus `terraform validate` are run by CI for all four roots.
These are static/provider-schema checks and do not replace an account-specific
review of quotas, engine availability, network reachability, IAM trust, cost,
backup restoration, or a reviewed Terraform plan. No CI job applies Terraform.

## Protected state bootstrap

Use an operator account with the required S3 permissions to provision the state
bucket once. Keep the bootstrap state in an approved administrative location and
back it up; this directory intentionally has no remote backend. Review cost and
retention before applying either configuration.

```sh
cd deployment/terraform/state-bootstrap
terraform init
terraform plan -var='state_bucket_name=<globally-unique-name>'
# Apply only after reviewing the plan and approving AWS access.
```

The bucket has public access blocked, versioning, server-side encryption, a TLS
only policy, incomplete multipart cleanup, and `prevent_destroy`. S3 native state
locking is enabled by the pinned Terraform 1.10.5 runtime with `use_lockfile=true`.

## Host plan inputs

Create a private tfvars file from `aws-platform/terraform.tfvars.example`; do not
commit it. Set the exact GitHub owner/repository and retrieve/verify the current
OIDC TLS thumbprint using AWS/GitHub documentation. `ssh_ingress_cidrs` defaults
to empty, which disables SSH ingress. If Ansible SSH setup is required, configure
an existing EC2 key pair with `ssh_key_name` and restrict ingress to the operator
VPN /32 or another approved CIDR. SSM is the deploy path and database ports are
never public.

```sh
cd deployment/terraform/aws-platform
terraform init -backend-config=backend.hcl
terraform fmt -check -recursive
terraform plan -var-file=private.tfvars -out=platform.tfplan
```

Review the exact saved plan, verify region, instance and storage cost, GitHub
OIDC trust, SSH CIDRs and the persistent data-volume plan, and obtain the
operator approval required for this environment. Only after approval, apply
that reviewed plan from the same configured backend:

```bash
terraform apply platform.tfplan
rm -f platform.tfplan
```

This is a manual infrastructure lifecycle. CI and image releases never run
these commands. Keep plan files private because they may contain sensitive
values; do not commit state, credentials, real private variables, plans or
locally configured backend files.

Configure GitHub repository variables from Terraform outputs:

- `AWS_REGION`
- `AWS_ACCOUNT_ID`
- `AWS_ECR_REPOSITORY` (repository URL)
- `AWS_PUBLISH_ROLE_ARN`
- `AWS_DEPLOY_ROLE_ARN`
- `PLATFORM_INSTANCE_ID`

Keep the `backup_bucket_name` output for Ansible's optional scheduled backup role.

The publish role accepts the `main` branch subject. The retained deployment
role accepts only the `production` environment subject, but no active release
runner currently uses it. If a release workflow is designed later, create a
protected GitHub environment named `production` with required human review and
branch/reviewer rules because the environment subject intentionally excludes the
branch name. Never put AWS access keys or image registry credentials in GitHub
secrets.

The EC2 instance role grants SSM managed-instance access, pull-only ECR access to
the platform repository, and put-only access to the encrypted backup prefix. The
GitHub publisher can push and scan that one ECR repo;
the production deployer can issue SSM commands to the configured instance. The
ECR authorization-token action requires `Resource: "*"`; image layer operations
are scoped to the single repository.

## Persistent data and initial host setup

The host's Docker data root is mounted on a separately encrypted gp3 EBS volume
with `prevent_destroy` and a final snapshot. Platform DB volumes live below that
Docker root, so replacement of the EC2 root disk does not silently erase the
control plane. Instance user data waits for the exact EBS volume ID and mounts
only an ext4 filesystem carrying the expected label. On first creation, the blank
volume is not formatted automatically. After reviewing the Terraform output and
volume ID, explicitly initialize it through SSM:

```sh
aws ssm send-command \
  --instance-ids <instance-id> \
  --document-name AWS-RunShellScript \
  --parameters 'commands=["sudo /usr/local/sbin/initialize-platform-data-volume --initialize-empty-volume"]'
```

The initializer checks the exact attached volume ID, filesystem signatures and
mount path before formatting a blank device. Normal boot and host replacement use
`--mount-existing`; an existing filesystem with the wrong label fails closed.
Existing Docker data on an already-running host is not migrated automatically:
back it up and perform a separately reviewed copy/restore before switching Docker's
data root.

The data-volume resource has `prevent_destroy`, so ordinary Terraform destroy
plans stop instead of deleting the only persistent copy. Teardown requires a
separate reviewed backup/snapshot procedure and an explicit lifecycle change.

The optional private S3 backup bucket has versioning, server-side encryption,
public-access blocks, a TLS-only policy, a 90-day current-object lifecycle and
30-day noncurrent-version retention. The instance role can only write below
`control-plane/`; it cannot list or delete backup objects. Supply the public age
recipient and bucket output to Ansible with `backup_enabled=true` to install a
daily systemd timer. The private age identity remains outside the host and bucket.
Enable that `pg_dump` timer only for the single-host Compose PostgreSQL runtime,
not when `enable_managed_services` selects RDS; use RDS automated backups and
snapshots for managed PostgreSQL.

For single-host recovery, the scheduled backup encrypts the PostgreSQL dump with
the operator's age public recipient before upload. The
`deployment/scripts/restore-control-plane.sh` utility requires the separately
held age identity, verifies decryption and archive readability, and restores into
a disposable isolated PostgreSQL container; it does not overwrite the live
database. A real recovery still requires an operator-reviewed cutover to a
restored database and validation before traffic resumes. For RDS, restore an AWS
automated backup or snapshot to a new instance, validate it, update Doppler, and
perform a separately reviewed application cutover. These restore paths have not
been exercised against a live staging host or AWS account.

To validate an uploaded single-host backup, use an operator AWS identity with
`s3:GetObject` limited to the exact `control-plane/*` prefix. The EC2 backup role
remains write-only. Download the encrypted dump and its checksum sidecar to a
private directory, verify the checksum, then run the isolated restore validator
with the age identity stored separately from the dump:

```sh
restore_dir="$(mktemp -d)"
chmod 700 "$restore_dir"
backup_bucket="<backup-bucket-name>"
backup_name="control-plane-<UTC-timestamp>.dump.age"
aws s3 cp "s3://${backup_bucket}/control-plane/${backup_name}" "$restore_dir/"
aws s3 cp "s3://${backup_bucket}/control-plane/${backup_name}.sha256" "$restore_dir/"
(cd "$restore_dir" && sha256sum --check "${backup_name}.sha256")
AGE_IDENTITY_FILE="/secure/operator/ownlayer-age-identity" \
  deployment/scripts/restore-control-plane.sh "$restore_dir/$backup_name"
rm -rf "$restore_dir"
```

The validator reports the restored Alembic revision and removes its network-isolated
temporary PostgreSQL container. It is a backup-integrity and schema check, not a
production cutover. For an actual single-host recovery, create a separate target
PostgreSQL volume and restore the verified dump there; do not restore over the
current database. Validate the candidate application against that target, then
switch the protected `DATABASE_URL` setting in Doppler during a reviewed cutover.
Keep the old database and the previous immutable image available until the new
deployment and a fresh backup are confirmed. For RDS, restore a snapshot to a new
instance and follow the same validate-before-cutover rule.

## Safe teardown

Before destroying the host, export any platform control-plane data using the
[backup utility](../scripts/backup-control-plane.sh), stop new resource requests, inspect
and remove developer resources through the platform lifecycle API, then review
the Terraform destroy plan and expected EC2/EBS/EIP costs. Preserve or deliberately
remove the Terraform state bucket through a separate reviewed process. Terraform
does not manage cleanup of individual developer DB containers or data volumes.
