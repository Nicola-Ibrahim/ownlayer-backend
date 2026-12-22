# Shared runtime base: all Python processes use the same interpreter and user.
FROM python:3.12-slim AS python-base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
RUN apt-get update \
    && apt-get install --no-install-recommends --yes ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 platform \
    && useradd --no-log-init --uid 10001 --gid 10001 --home-dir /app platform
WORKDIR /app

FROM ghcr.io/astral-sh/uv:0.8.6 AS uv

# The common build installs only locked backend dependencies and builds one wheel.
FROM python-base AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
RUN uv build --wheel --out-dir /wheels \
    && uv pip install --python /app/.venv/bin/python --no-deps /wheels/*.whl

# The infrastructure variant adds the declared optional Ansible dependency to
# the same locked runtime and installs the same wheel.
FROM build AS infrastructure-build
RUN uv sync --frozen --no-dev --no-install-project --extra customer-infrastructure \
    && uv pip install --python /app/.venv/bin/python --no-deps /wheels/*.whl

FROM python-base AS api-runtime
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/alembic.ini /app/alembic.ini
COPY --from=build /app/migrations /app/migrations
COPY scripts/docker/migrate.sh /usr/local/bin/ownlayer-migrate
COPY scripts/docker/process-healthcheck.py /usr/local/bin/ownlayer-process-healthcheck
RUN chmod 0755 /usr/local/bin/ownlayer-migrate /usr/local/bin/ownlayer-process-healthcheck
USER 10001:10001
EXPOSE 8000
CMD ["fastapi", "run", "--entrypoint", "api.asgi:app"]

FROM python-base AS worker-runtime
COPY --from=build /app/.venv /app/.venv
COPY scripts/docker/process-healthcheck.py /usr/local/bin/ownlayer-process-healthcheck
RUN chmod 0755 /usr/local/bin/ownlayer-process-healthcheck
USER 10001:10001
CMD ["taskiq", "worker", "--workers", "1", "--max-async-tasks", "10", "--max-prefetch", "0", "--ack-type", "when_saved", "--wait-tasks-timeout", "60", "--shutdown-timeout", "60", "worker.runtime:broker"]

FROM python-base AS infrastructure-runtime
ENV ANSIBLE_HOME=/tmp/ansible ANSIBLE_LOCAL_TEMP=/tmp/ansible/local
ARG TARGETARCH
USER root
RUN apt-get update \
    && apt-get install --no-install-recommends --yes openssh-client \
    && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) terraform_sha256=0566a24f5332098b15716ebc394be503f4094acba5ba529bf5eb0698ed5e2a90 ;; \
      arm64) terraform_sha256=0ca5d6977c7c46bfa4bbe030030b911e897cf0cb72bff5525fb76c10f1c3409a ;; \
      *) echo "Unsupported Terraform image architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    python -c 'import sys; from urllib.request import urlretrieve; urlretrieve(sys.argv[1], sys.argv[2])' \
      "https://releases.hashicorp.com/terraform/1.10.5/terraform_1.10.5_linux_${TARGETARCH}.zip" \
      /tmp/terraform.zip; \
    echo "$terraform_sha256  /tmp/terraform.zip" | sha256sum --check --status; \
    python -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract("terraform", sys.argv[2])' \
      /tmp/terraform.zip /usr/local/bin; \
    chmod 0755 /usr/local/bin/terraform; \
    rm /tmp/terraform.zip
COPY --from=infrastructure-build /app/.venv /app/.venv
COPY scripts/docker/process-healthcheck.py /usr/local/bin/ownlayer-process-healthcheck
COPY src/worker/templates/terraform/aws-customer-vps/1.0.0/ /app/worker/templates/terraform/aws-customer-vps/1.0.0/
COPY src/worker/templates/ansible/customer-vps/1.0.0/ /app/worker/templates/ansible/customer-vps/1.0.0/
RUN /usr/local/bin/terraform fmt -check -recursive /app/worker/templates/terraform/aws-customer-vps/1.0.0 \
    && /usr/local/bin/terraform -chdir=/app/worker/templates/terraform/aws-customer-vps/1.0.0 init \
      -backend=false -input=false -lockfile=readonly \
    && /usr/local/bin/terraform -chdir=/app/worker/templates/terraform/aws-customer-vps/1.0.0 validate \
    && rm -rf /app/worker/templates/terraform/aws-customer-vps/1.0.0/.terraform \
    && mkdir -p /tmp/ansible/local \
    && chmod 0755 /usr/local/bin/ownlayer-process-healthcheck \
    && chown -R 10001:10001 /app/worker/templates /tmp/ansible
USER 10001:10001
CMD ["taskiq", "worker", "--workers", "1", "--max-async-tasks", "2", "--max-prefetch", "0", "--ack-type", "when_saved", "--wait-tasks-timeout", "60", "--shutdown-timeout", "60", "worker.infrastructure_runtime:broker"]

FROM openpolicyagent/opa:1.0.1-static AS opa-runtime
COPY --chown=10001:10001 policies/*.rego /policies/
USER 10001:10001
EXPOSE 8181
CMD ["run", "--server", "--addr=0.0.0.0:8181", "/policies"]
