# syntax=docker/dockerfile:1.7

FROM ghcr.io/astral-sh/uv:0.8.6@sha256:6d9911b9f5703ed5f570d8032f2bfacc524e12f77d88e1e8f39eec742811a983 AS uv

FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS build
ENV PATH="/app/.venv/bin:$PATH" UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
COPY --from=uv /uv /bin/uv
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-editable --extra customer-infrastructure

FROM dopplerhq/cli:3.77.1@sha256:955488ce31f51293e8f956fa1ce138664134699350d5ad690a5d7889ef92af87 AS doppler

FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS worker
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH" \
    HOME=/tmp ANSIBLE_HOME=/tmp/ansible \
    ANSIBLE_LOCAL_TEMP=/tmp/ansible/local
RUN apt-get update \
    && apt-get install --no-install-recommends --yes ca-certificates openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 platform \
    && useradd --no-log-init --uid 10001 --gid 10001 --home-dir /app platform \
    && mkdir -p /tmp/ansible/local
WORKDIR /app
ARG TARGETARCH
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
COPY --from=build /app/.venv /app/.venv
COPY --from=doppler /bin/doppler /usr/local/bin/doppler
COPY src/worker/templates/terraform/ /app/worker/templates/terraform/
COPY src/worker/templates/ansible/ /app/worker/templates/ansible/
COPY scripts/docker/process-healthcheck.py /usr/local/bin/ownlayer-process-healthcheck
COPY scripts/docker/doppler-entrypoint.sh /usr/local/bin/ownlayer-doppler-entrypoint
COPY scripts/docker/worker-start.sh /usr/local/bin/ownlayer-worker-start
COPY scripts/docker/scheduler-start.sh /usr/local/bin/ownlayer-scheduler-start
RUN /usr/local/bin/terraform fmt -check -recursive /app/worker/templates/terraform/aws-customer-vps/1.0.0 \
    && /usr/local/bin/terraform -chdir=/app/worker/templates/terraform/aws-customer-vps/1.0.0 init \
      -backend=false -input=false -lockfile=readonly \
    && /usr/local/bin/terraform -chdir=/app/worker/templates/terraform/aws-customer-vps/1.0.0 validate \
    && rm -rf /app/worker/templates/terraform/aws-customer-vps/1.0.0/.terraform \
    && chmod 0755 /usr/local/bin/doppler /usr/local/bin/ownlayer-process-healthcheck \
      /usr/local/bin/ownlayer-doppler-entrypoint \
      /usr/local/bin/ownlayer-worker-start /usr/local/bin/ownlayer-scheduler-start \
    && chmod -R go-rwx /tmp/ansible \
    && chown -R 10001:10001 /app/worker/templates /tmp/ansible
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/ownlayer-doppler-entrypoint"]
CMD ["/usr/local/bin/ownlayer-worker-start"]
