"""Opt-in real HTTP/PostgreSQL/Docker acceptance; owns only its UUID-labeled objects."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import docker
import psycopg
import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import Session
from test_browser_identity_postgres import ORIGIN, PASSWORD, seed_user
from test_foundation_postgres import (
    PEPPER,
    async_engine_for,
    client_for,
)

from backend_settings import BackendSettings
from hub.application.resources.provisioning import (
    ResourceWorkerHandler,
)
from hub.domain.resources.operation import OperationRetryPolicy
from hub.infra.persistence.execution.effect_guards import PostgresResourceEffectGuard
from hub.infra.persistence.execution.provisioning import SqlAlchemyProvisioningQueue
from hub.infra.persistence.models.resources import (
    Operation,
    QuotaBudget,
    Reservation,
    Resource,
    ResourceSecret,
)
from hub.infra.provisioning.adapters.docker_postgres import (
    DockerPostgresProvider,
)
from hub.infra.security.credentials import (
    FernetResourceCredentialCipher,
    SecureDatabaseCredentialGenerator,
)
from shared.db.settings import DatabaseSettings

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("cleanup_reason", ["explicit", "expiry"])
def test_request_connect_restart_extend_delete(postgres_engine, cleanup_reason):
    socket = os.environ.get("PLATFORM_TEST_DOCKER_URL")
    if not socket:
        pytest.skip("Set PLATFORM_TEST_DOCKER_URL to an isolated permitted local Docker socket")
    assert socket.startswith("unix://")
    installation = uuid4()
    key = Fernet.generate_key().decode()
    config = (
        BackendSettings(
            token_pepper=PEPPER,
            installation_id=installation,
            resource_key=key,
            resource_key_id="acceptance",
            local_provider_enabled=True,
            docker_url=socket,
        ),
        DatabaseSettings(database_url=postgres_engine.url.render_as_string(hide_password=False)),
    )
    _, project_id, username = seed_user(postgres_engine)
    _, foreign_project_id, foreign_name = seed_user(postgres_engine, role="developer")
    with Session(postgres_engine) as session, session.begin():
        session.add(
            QuotaBudget(
                scope="target",
                scope_id="local",
                max_resources=2,
                max_cpu_millis=2000,
                max_memory_bytes=2**31,
                max_storage_bytes=2**32,
            )
        )
    database = async_engine_for(postgres_engine)
    cipher = FernetResourceCredentialCipher(key, "acceptance")
    provider = DockerPostgresProvider(socket, "postgres:16", "16")
    daemon = docker.DockerClient(base_url=socket)
    queue = SqlAlchemyProvisioningQueue(
        async_sessionmaker(database, expire_on_commit=False),
        installation,
        cipher,
        "acceptance",
    )
    job = None
    try:
        with (
            client_for(postgres_engine, config) as client,
            client_for(postgres_engine, config) as foreign_client,
        ):
            login = client.post(
                "/api/v1/auth/login",
                headers={"Origin": ORIGIN},
                json={"username": username, "password": PASSWORD},
            )
            foreign_login = foreign_client.post(
                "/api/v1/auth/login",
                headers={"Origin": ORIGIN},
                json={
                    "username": foreign_name,
                    "password": PASSWORD,
                },
            )
            assert login.status_code == foreign_login.status_code == 200
            headers = {
                "Origin": ORIGIN,
                "X-CSRF-Token": login.json()["csrf_token"],
                "Idempotency-Key": "acceptance",
            }
            foreign_headers = {
                "Origin": ORIGIN,
                "X-CSRF-Token": foreign_login.json()["csrf_token"],
            }
            project = client.get("/api/v1/projects", headers=headers).json()[0]
            body = {
                "environment_id": project["environments"][0]["id"],
                "display_name": "acceptance-db",
                "template_id": "postgres",
                "version": "16",
                "target_id": "local",
                "size_id": "small",
                "ttl_seconds": 3600,
            }
            first = client.post(
                f"/api/v1/projects/{project['project_id']}/resources", json=body, headers=headers
            )
            assert first.status_code == 202
            accepted = first.json()
            assert (
                client.post(
                    f"/api/v1/projects/{project['project_id']}/resources",
                    json=body,
                    headers=headers,
                ).json()
                == accepted
            )
            resource_id, operation_id = (
                UUID(accepted["resource_id"]),
                UUID(accepted["operation_id"]),
            )
            # Simulate a worker process stopping after the effect but before its completion write.
            initial_worker = ResourceWorkerHandler(
                queue,
                {"local": provider},
                PostgresResourceEffectGuard(database),
                installation,
                OperationRetryPolicy(),
                SecureDatabaseCredentialGenerator(),
            )
            job = asyncio.run(initial_worker.claim_operation())
            assert job is not None and job.resource_id == resource_id
            endpoint = asyncio.run(provider.provision(job))
            with Session(postgres_engine) as session, session.begin():
                session.get(Operation, operation_id).claim_expires_at = datetime.now(
                    UTC
                ) - timedelta(seconds=1)
            restarted_queue = SqlAlchemyProvisioningQueue(
                async_sessionmaker(database, expire_on_commit=False),
                installation,
                cipher,
                "acceptance",
            )
            restarted = ResourceWorkerHandler(
                restarted_queue,
                {"local": provider},
                PostgresResourceEffectGuard(database),
                installation,
                OperationRetryPolicy(),
                SecureDatabaseCredentialGenerator(),
            )
            assert asyncio.run(restarted.tick())
            view = client.get(f"/api/v1/resources/{resource_id}", headers=headers).json()
            assert view["status"] == "ready"
            owned = daemon.containers.list(
                all=True,
                filters={
                    "label": [
                        f"devops-hub.installation={installation}",
                        f"devops-hub.resource={resource_id}",
                    ]
                },
            )
            assert len(owned) == 1
            owned[0].restart(timeout=10)
            # Provision retry adopts the same object and credentials after a real container restart.
            assert asyncio.run(provider.provision(job)).host == endpoint.host
            # Docker may reassign an ephemeral host port on restart. Reconciliation
            # must persist its new observed endpoint before returning connection info.
            asyncio.run(restarted.reconcile())
            assert asyncio.run(restarted.tick())
            connection = client.post(f"/api/v1/resources/{resource_id}/connection", headers=headers)
            assert connection.status_code == 200
            assert "no-store" in connection.headers["cache-control"]
            assert (
                foreign_client.post(
                    f"/api/v1/resources/{resource_id}/connection", headers=foreign_headers
                ).status_code
                == 404
            )
            assert (
                foreign_client.get(
                    f"/api/v1/resources/{resource_id}", headers=foreign_headers
                ).status_code
                == 404
            )
            assert (
                foreign_client.delete(
                    f"/api/v1/resources/{resource_id}", headers=foreign_headers
                ).status_code
                == 404
            )
            assert (
                foreign_client.post(
                    f"/api/v1/resources/{resource_id}/renew",
                    headers=foreign_headers,
                    json={
                        "expected_revision": view["revision"],
                        "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
                    },
                ).status_code
                == 404
            )
            secret = connection.json()["connection_string"]
            ordinary = client.get(
                f"/api/v1/projects/{project['project_id']}/resources", headers=headers
            )
            assert job.credentials.password not in ordinary.text
            assert secret not in ordinary.text
            with psycopg.connect(secret) as db:
                db.execute("CREATE TABLE acceptance (value integer)")
                db.execute("INSERT INTO acceptance VALUES (42)")
                assert db.execute("SELECT value FROM acceptance").fetchone() == (42,)
                assert db.execute(
                    "SELECT rolsuper FROM pg_roles WHERE rolname=current_user"
                ).fetchone() == (False,)
            renewal = {
                "expected_revision": view["revision"],
                "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            }
            assert (
                client.post(
                    f"/api/v1/resources/{resource_id}/renew", json=renewal, headers=headers
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/v1/resources/{resource_id}/renew", json=renewal, headers=headers
                ).status_code
                == 409
            )
            if cleanup_reason == "expiry":
                with Session(postgres_engine) as session, session.begin():
                    row = session.get(Resource, resource_id)
                    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
                assert asyncio.run(restarted.tick())
            deletion = client.delete(f"/api/v1/resources/{resource_id}", headers=headers)
            assert deletion.status_code == 202
            assert (
                client.delete(f"/api/v1/resources/{resource_id}", headers=headers).json()
                == deletion.json()
            )
            if cleanup_reason == "explicit":
                assert asyncio.run(restarted.tick())
            assert (
                client.get(f"/api/v1/resources/{resource_id}", headers=headers).json()["status"]
                == "deleted"
            )
            assert asyncio.run(provider.discover(installation)) == ()
            with pytest.raises(psycopg.OperationalError):
                psycopg.connect(secret, connect_timeout=1)
            with Session(postgres_engine) as session:
                assert session.get(Reservation, resource_id).released_at is not None
                assert session.get(ResourceSecret, resource_id) is None
            assert (
                client.post(
                    f"/api/v1/projects/{project['project_id']}/resources",
                    json=body,
                    headers=headers,
                ).json()
                == accepted
            )
    finally:
        if job is not None:
            asyncio.run(provider.delete(job))
        daemon.close()
        asyncio.run(database.dispose())
