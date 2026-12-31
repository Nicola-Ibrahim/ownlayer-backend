# syntax=docker/dockerfile:1.7

FROM ghcr.io/astral-sh/uv:0.8.6@sha256:6d9911b9f5703ed5f570d8032f2bfacc524e12f77d88e1e8f39eec742811a983 AS uv

FROM python:3.14.11-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS build
ENV PATH="/app/.venv/bin:$PATH" UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
COPY --from=uv /uv /bin/uv
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY worker/pyproject.toml worker/pyproject.toml
COPY packages/contracts/pyproject.toml packages/contracts/pyproject.toml
COPY packages/shared/pyproject.toml packages/shared/pyproject.toml
COPY backend/src backend/src
COPY packages/contracts/src packages/contracts/src
COPY packages/shared/src packages/shared/src
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-editable --package ownlayer-backend

FROM python:3.14.11-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH" \
    HOME=/tmp
RUN groupadd --gid 10001 platform \
    && useradd --no-log-init --uid 10001 --gid 10001 --home-dir /app platform
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY backend/alembic.ini /app/alembic.ini
COPY backend/migrations /app/migrations
COPY --chmod=0755 scripts/docker/migrate.sh /usr/local/bin/ownlayer-migrate
COPY --chmod=0755 scripts/docker/process-healthcheck.py /usr/local/bin/ownlayer-process-healthcheck
USER 10001:10001
EXPOSE 8000
CMD ["fastapi", "run", "--entrypoint", "api.asgi:app"]
