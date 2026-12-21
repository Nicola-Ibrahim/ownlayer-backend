FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.8.6 /uv /bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --extra customer-infrastructure
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
RUN uv build --wheel --out-dir /wheels \
    && uv pip install --python /app/.venv/bin/python --no-deps /wheels/*.whl

FROM python:3.12-slim AS infrastructure-runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH" \
    ANSIBLE_HOME=/tmp/ansible ANSIBLE_LOCAL_TEMP=/tmp/ansible/local
ARG TARGETARCH
RUN apt-get update \
    && apt-get install --no-install-recommends --yes ca-certificates curl openssh-client unzip \
    && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) terraform_sha256=0566a24f5332098b15716ebc394be503f4094acba5ba529bf5eb0698ed5e2a90 ;; \
      arm64) terraform_sha256=0ca5d6977c7c46bfa4bbe030030b911e897cf0cb72bff5525fb76c10f1c3409a ;; \
      *) echo "Unsupported Terraform image architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl --fail --silent --show-error --location \
      "https://releases.hashicorp.com/terraform/1.10.5/terraform_1.10.5_linux_${TARGETARCH}.zip" \
      --output /tmp/terraform.zip; \
    echo "$terraform_sha256  /tmp/terraform.zip" | sha256sum --check --status; \
    unzip -q /tmp/terraform.zip -d /usr/local/bin; \
    chmod 0755 /usr/local/bin/terraform; \
    rm /tmp/terraform.zip
COPY --from=build /app/.venv /app/.venv
COPY scripts/docker/process-healthcheck.py /usr/local/bin/ownlayer-process-healthcheck
COPY infrastructure/terraform/aws-customer-vps/ /app/infrastructure/terraform/aws-customer-vps/
RUN /usr/local/bin/terraform fmt -check -recursive /app/infrastructure/terraform/aws-customer-vps \
    && /usr/local/bin/terraform -chdir=/app/infrastructure/terraform/aws-customer-vps init \
      -backend=false -lockfile=readonly \
    && /usr/local/bin/terraform -chdir=/app/infrastructure/terraform/aws-customer-vps validate \
    && rm -rf /app/infrastructure/terraform/aws-customer-vps/.terraform
RUN groupadd --gid 10001 platform \
    && useradd --no-log-init --uid 10001 --gid 10001 --home-dir /app platform \
    && chown -R 10001:10001 /app
WORKDIR /app
USER 10001:10001
CMD ["taskiq", "worker", "worker.infrastructure_runtime:broker"]
