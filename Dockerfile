FROM openpolicyagent/opa:1.0.1-static AS opa
COPY infrastructure/policies/*.rego /policies/
EXPOSE 8181
CMD ["run", "--server", "--addr=0.0.0.0:8181", "/policies"]

# Build the locked wheel once, then install only runtime dependencies and the wheel.
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.8.6 /uv /bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
RUN uv build --wheel --out-dir /wheels \
    && uv pip install --python /app/.venv/bin/python --no-deps /wheels/*.whl

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
RUN groupadd --gid 10001 platform \
    && useradd --no-log-init --uid 10001 --gid 10001 --home-dir /app platform
RUN apt-get update \
    && apt-get install --no-install-recommends --yes ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/alembic.ini /app/alembic.ini
COPY --from=build /app/migrations /app/migrations
COPY scripts/docker/migrate.sh /usr/local/bin/ownlayer-migrate
COPY scripts/docker/process-healthcheck.py /usr/local/bin/ownlayer-process-healthcheck
RUN chmod 0755 /usr/local/bin/ownlayer-migrate /usr/local/bin/ownlayer-process-healthcheck
USER 10001:10001
EXPOSE 8000
CMD ["fastapi", "run", "--entrypoint", "api.asgi:app"]
