# Local AWS Emulator

Run these commands from the repository root with Docker Desktop running. Docker
BuildKit selects the latest official AWS Emulator RPM for Apple Silicon
(`aarch64`) or Intel (`x86_64`). See the
[AWS Emulator Docker guide](https://docs.aws.amazon.com/emulator/latest/userguide/getting-started-docker.html).

```sh
mkdir -p -m 700 scripts/development/aws-emulator/.local
docker compose -f scripts/development/aws-emulator/compose.yaml build --pull --no-cache
docker compose -f scripts/development/aws-emulator/compose.yaml up -d
```

Compose publishes HTTPS only at `127.0.0.1:9297`. Authentication remains
enabled and telemetry is disabled. The bind mount stores the emulator's
generated credentials and CA certificate in `scripts/development/aws-emulator/.local/9297/`
outside the container. Git and the Docker build exclude the mounted directory.
The emulator can remove these per-run files on clean shutdown and regenerate
them on startup. Emulated resources are held in memory.

## Verify the endpoint and account

With AWS CLI installed, wait for the CA file to appear, then run:

```sh
(
  set -eu
  runtime="$PWD/scripts/development/aws-emulator/.local/9297"
  curl --noproxy '*' -fsS --cacert "$runtime/ca.pem" \
    https://127.0.0.1:9297/__admin/health
  account="$(env -i PATH="$PATH" \
    AWS_CONFIG_FILE=/dev/null \
    AWS_SHARED_CREDENTIALS_FILE="$runtime/emulator_credentials" \
    AWS_CA_BUNDLE="$runtime/ca.pem" \
    AWS_EC2_METADATA_DISABLED=true \
    aws --no-cli-pager --region us-west-2 \
    --endpoint-url https://127.0.0.1:9297 \
    sts get-caller-identity --query Account --output text)"
  if [ "$account" != "000000000000" ]; then
    echo "Expected AWS Emulator account 000000000000" >&2
    exit 1
  fi
  printf '\nVerified AWS Emulator account %s\n' "$account"
)
```

## Initialize local Terraform

Use a clean environment with the emulator URL as the default AWS endpoint.
The local provider uses the generated credentials, sends STS and IAM traffic
to loopback explicitly, and allows only account `000000000000`. Configure an
explicit loopback endpoint for each service before adding its first resource.
This root keeps its state in a separate local backend.

```sh
(
  set -eu
  local_terraform() {
    env -i PATH="$PATH" HOME="$HOME" \
      AWS_ENDPOINT_URL=https://127.0.0.1:9297 \
      AWS_EC2_METADATA_DISABLED=true \
      terraform -chdir=infrastructure/terraform/local "$@"
  }
  local_terraform init
  local_terraform validate
)
```

Stop the emulator with `docker compose -f scripts/development/aws-emulator/compose.yaml down`.
