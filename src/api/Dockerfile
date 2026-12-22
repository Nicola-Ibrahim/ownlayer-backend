# syntax=docker/dockerfile:1.7

FROM ghcr.io/astral-sh/uv:0.8.6 AS uv

FROM python:3.12-slim AS build
ENV PATH="/app/.venv/bin:$PATH" UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
COPY --from=uv /uv /bin/uv
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
RUN uv build --wheel --out-dir /wheels \
    && uv pip install --python /app/.venv/bin/python --no-deps /wheels/*.whl

FROM dopplerhq/cli:3.77.1@sha256:955488ce31f51293e8f956fa1ce138664134699350d5ad690a5d7889ef92af87 AS doppler

FROM python:3.12-slim AS api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH" \
    HOME=/tmp DOPPLER_CONFIG_DIR=/tmp/doppler
RUN apt-get update \
    && apt-get install --no-install-recommends --yes util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 platform \
    && useradd --no-log-init --uid 10001 --gid 10001 --home-dir /app platform
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/alembic.ini /app/alembic.ini
COPY --from=build /app/migrations /app/migrations
COPY --from=doppler /bin/doppler /usr/local/bin/doppler
COPY scripts/docker/migrate.sh /usr/local/bin/ownlayer-migrate
COPY scripts/docker/process-healthcheck.py /usr/local/bin/ownlayer-process-healthcheck
COPY scripts/docker/doppler-entrypoint.sh /usr/local/bin/ownlayer-doppler-entrypoint
RUN chmod 0755 /usr/local/bin/doppler /usr/local/bin/ownlayer-migrate \
    /usr/local/bin/ownlayer-doppler-entrypoint \
    /usr/local/bin/ownlayer-process-healthcheck
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/ownlayer-doppler-entrypoint"]
EXPOSE 8000
CMD ["fastapi", "run", "--entrypoint", "api.asgi:app"]
