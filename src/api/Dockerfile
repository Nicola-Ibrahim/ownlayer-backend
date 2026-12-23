# syntax=docker/dockerfile:1.7

FROM ghcr.io/astral-sh/uv:0.8.6 AS uv

FROM python:3.12-slim AS build
ENV PATH="/app/.venv/bin:$PATH" UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
COPY --from=uv /uv /bin/uv
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-editable

FROM dopplerhq/cli:3.77.1 AS doppler

FROM python:3.12-slim AS api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH" \
    HOME=/tmp
RUN groupadd --gid 10001 platform \
    && useradd --no-log-init --uid 10001 --gid 10001 --home-dir /app platform
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY alembic.ini /app/alembic.ini
COPY migrations /app/migrations
COPY --from=doppler /bin/doppler /usr/local/bin/doppler
COPY --chmod=0755 scripts/docker/migrate.sh /usr/local/bin/ownlayer-migrate
COPY --chmod=0755 scripts/docker/doppler-entrypoint.sh /usr/local/bin/ownlayer-doppler-entrypoint
RUN chmod 0755 /usr/local/bin/doppler
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/ownlayer-doppler-entrypoint"]
EXPOSE 8000
CMD ["fastapi", "run", "--entrypoint", "api.asgi:app"]
