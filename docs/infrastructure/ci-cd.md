# CI and release

## Pull request and main-branch CI

```mermaid
flowchart LR
    Change["Pull request / main"] --> Quality["Ruff, format, mypy"]
    Quality --> Tests["Unit, script, PostgreSQL, and OPA tests"]
    Tests --> AMD64["Build native AMD64 API / Worker / OPA images"]
    AMD64 --> Acceptance["Packaged container acceptance"]
    Change --> Terraform["Terraform format and validation"]
    Change --> ARM64["Independent ARM64 image validation"]
    Acceptance --> CI["Final CI result"]
    Terraform --> CI
    ARM64 --> CI
```

CI builds native AMD64 images for packaged-stack acceptance and independently validates API,
Worker, and OPA images for ARM64. It validates customer templates and platform Terraform syntax
without AWS credentials or apply. The exact gates live in
[`.github/workflows/ci.yml`](../../.github/workflows/ci.yml).

## Authorized release

```mermaid
flowchart TB
    Tag["Protected semantic version tag"] --> Authorize["Verify reviewed main history and release authorization"]
    Authorize --> CI["Run reusable CI"]
    CI --> Build["Build multi-architecture API, Worker, and OPA candidates"]
    Build --> Scan["Scan and run packaged acceptance by digest"]
    Scan --> Promote["Promote the same verified digests to version tags"]
```

Release builds and scans immutable candidate digests, runs acceptance against those exact images,
then assigns version tags to the same image manifests. The workflow does not rebuild during
promotion.

## Deployment ownership

- Application image publication is implemented by the release workflow.
- There is no active Ownlayer AWS application-deployment workflow or automated migration job for
  production. The transitional EC2 IAM deploy role is retained infrastructure, not an active
  deployment runner.
- Infrastructure plans and applies are separate operator-controlled actions. CI and normal release
  do not apply Terraform or provision AWS.
- Customer GitHub Actions build and deploy workflows are product templates and deploy customer
  applications; they are not the Ownlayer backend deployment pipeline.

Sources: [CI](../../.github/workflows/ci.yml) · [Release](../../.github/workflows/release.yml) · [platform Terraform](../../deployment/terraform/)
