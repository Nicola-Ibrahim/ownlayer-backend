"""PostgreSQL checks opt in to a disposable database, then isolate each test in a schema."""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url

TEST_SETTINGS = {
    "BACKEND_ENVIRONMENT": "test",
    "BACKEND_TOKEN_PEPPER": "unit-test-backend-token-pepper-at-least-32-characters",
    "BACKEND_RESOURCE_KEY_ID": "test",
    "BACKEND_DOCKER_URL": "unix:///var/run/docker.sock",
    "BACKEND_POSTGRES_IMAGE": "postgres:16",
    "BACKEND_POSTGRES_VERSION": "16",
    "BACKEND_ADVERTISED_HOST": "127.0.0.1",
    "BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED": "false",
    "BACKEND_LOCAL_PROVIDER_ENABLED": "false",
    "BACKEND_LOCAL_TARGET_MAX_RESOURCES": "10",
    "BACKEND_LOCAL_TARGET_MAX_CPU_MILLIS": "10000",
    "BACKEND_LOCAL_TARGET_MAX_MEMORY_BYTES": "10737418240",
    "BACKEND_LOCAL_TARGET_MAX_STORAGE_BYTES": "107374182400",
    "BACKEND_OPA_URL": "http://opa:8181",
    "BACKEND_GITHUB_API_URL": "https://api.github.com",
    "API_TITLE": "Ownlayer API",
    "API_VERSION": "0.1.0",
    "API_DESCRIPTION": (
        "Ownlayer API for organization and project hosting, customer-owned infrastructure, "
        "and application delivery."
    ),
    "API_OPENAPI_URL": "/openapi.json",
    "API_DOCS_URL": "/docs",
    "API_REDOC_URL": "/redoc",
    "API_ALLOWED_ORIGINS": '["http://localhost:3000","http://127.0.0.1:3000"]',
    "API_TRUSTED_HOSTS": "[]",
    "API_COOKIE_SECURE": "true",
    "DATABASE_URL": "postgresql+psycopg://platform:test@localhost/devops_hub_test",
    "DATABASE_CONNECT_TIMEOUT": "3",
    "DATABASE_POOL_SIZE": "5",
    "DATABASE_MAX_OVERFLOW": "5",
    "DATABASE_POOL_TIMEOUT": "30",
    "DATABASE_POOL_RECYCLE_SECONDS": "1800",
    "TASKIQ_REDIS_URL": "redis://redis:6379/0",
    "TASKIQ_QUEUE_NAME": "devops-hub:tasks",
    "TASKIQ_CONSUMER_GROUP": "devops-hub-workers",
    "TASKIQ_MAX_CONNECTIONS": "20",
    "TASKIQ_STREAM_MAX_LENGTH": "100000",
    "TASKIQ_IDLE_TIMEOUT_MS": "3600000",
    "TASKIQ_RECLAIM_LOCK_TIMEOUT_SECONDS": "30",
    "TASKIQ_OUTBOX_BATCH_SIZE": "100",
    "TASKIQ_OUTBOX_LEASE_SECONDS": "60",
    "TASKIQ_OUTBOX_RETRY_DELAY_SECONDS": "5",
    "TASKIQ_RECOVERY_REARM_SECONDS": "300",
    "TASKIQ_RETRY_COUNT": "5",
    "TASKIQ_RETRY_DELAY_SECONDS": "5",
    "TASKIQ_RETRY_MAX_DELAY_SECONDS": "120",
}
for setting_name, setting_value in TEST_SETTINGS.items():
    os.environ.setdefault(setting_name, setting_value)


def migration_config(connection):
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


def worker_migration_config(connection):
    config = Config(str(Path(__file__).parents[1] / "worker-alembic.ini"))
    config.attributes["connection"] = connection
    return config


def add_test_organization(session, owner_id, organization_id=None):
    """Seed one customer and its owner for direct persistence integration tests."""
    from uuid import uuid4

    from hub.infra.persistence.organizations.models import (
        OrganizationMembershipRow,
        OrganizationRow,
    )

    organization_id = organization_id or uuid4()
    session.add(OrganizationRow(id=organization_id, name=f"test-{organization_id}"))
    # Membership has no ORM relationship to order inserts through the unit of
    # work, so persist its tenant row first to satisfy the database foreign key.
    session.flush()
    session.add(
        OrganizationMembershipRow(
            organization_id=organization_id,
            user_id=owner_id,
            role="owner",
            active=True,
        )
    )
    return organization_id


def add_test_organization_member(session, organization_id, user_id, role="member"):
    from hub.infra.persistence.organizations.models import OrganizationMembershipRow

    session.add(
        OrganizationMembershipRow(
            organization_id=organization_id,
            user_id=user_id,
            role=role,
            active=True,
        )
    )


def validated_test_url(raw: str, environment: dict[str, str] | None = None) -> URL:
    """Validate the effective libpq destination, not just the URL authority."""
    environment = dict(os.environ) if environment is None else environment
    if any(environment.get(key) for key in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")):
        raise ValueError("Connection environment overrides are not allowed for integration checks")
    url = make_url(raw)
    # Only a single host override is supported (needed for temporary Unix sockets).
    # Reject service, hostaddr, dbname, options and all other libpq URL overrides.
    if set(url.query) - {"host"}:
        raise ValueError("Connection query overrides are not allowed for integration checks")
    effective_host = url.query.get("host", url.host)
    local = isinstance(effective_host, str) and (
        effective_host in {"localhost", "127.0.0.1", "::1"}
        or (effective_host.startswith("/") and "," not in effective_host)
    )
    if (
        url.drivername != "postgresql+psycopg"
        or not (url.database or "").startswith("devops_hub_test")
        or not local
    ):
        raise ValueError("Integration checks require a local database named devops_hub_test*")
    return url


@pytest.fixture
def postgres_engine():
    raw = os.environ.get("PLATFORM_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Set PLATFORM_TEST_DATABASE_URL to an isolated devops_hub_test database")
    try:
        url = validated_test_url(raw)
    except ValueError:
        pytest.fail(
            "Unsafe integration database configuration; use a local devops_hub_test database"
        )
    schema = "test_" + uuid4().hex
    admin = create_engine(url, hide_parameters=True)
    engine = create_engine(
        url, connect_args={"options": f"-csearch_path={schema}"}, hide_parameters=True
    )
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        with engine.begin() as connection:
            command.upgrade(migration_config(connection), "head")
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
