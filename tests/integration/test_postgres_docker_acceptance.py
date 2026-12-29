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

from api.settings.config import APISettings
from backend_settings import BackendSettings
from hub.domain.resources.operation import OperationRetryPolicy
from hub.infra.persistence.resources.models import (
    QuotaBudgetRow,
    ReservationRow,
    ResourceOperationRow,
    ResourceRow,
    ResourceSecretRow,
)
from hub.infra.security.credentials import FernetResourceCredentialCipher
from shared.db.settings import DatabaseSettings
from worker.jobs.resources.execute_operation import (
    ExecuteResourceOperationJob,
)
from worker.jobs.resources.expiration import ExpireResourceLeasesJob
from worker.jobs.resources.reconciliation import ReconcileResourceProvidersJob
from worker.persistence.effect_guards import PostgresResourceEffectGuard
from worker.persistence.resource_operations import SQLAlchemyResourceExecutionRepository
from worker.providers.docker.postgres import (
    DockerPostgresProvider,
)
from worker.providers.security import SecureDatabaseCredentialGenerator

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
        APISettings(cookie_secure=False, allowed_origins=(ORIGIN,)),
    )
    _, project_id, username = seed_user(postgres_engine)
    _, foreign_project_id, foreign_name = seed_user(postgres_engine, role="developer")
    with Session(postgres_engine) as session, session.begin():
        session.add(
            QuotaBudgetRow(
                scope="project",
                scope_id=str(project_id),
                max_resources=2,
                max_cpu_millis=2000,
                max_memory_bytes=2**31,
                max_storage_bytes=2**32,
            )
        )
        session.add(
            QuotaBudgetRow(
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
    queue = SQLAlchemyResourceExecutionRepository(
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
            project_response = client.get("/api/v1/projects", headers=headers)
            assert project_response.status_code == 200, project_response.text
            project = project_response.json()["items"][0]
            if not project["environments"]:
                environment_response = client.post(
                    f"/api/v1/projects/{project['project_id']}/environments",
                    json={"name": "integration"},
                    headers=headers,
                )
                assert environment_response.status_code == 201, environment_response.text
                project["environments"].append(environment_response.json())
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
            assert first.status_code == 202, first.text
            accepted = first.json()
            replay = client.post(
                f"/api/v1/projects/{project['project_id']}/resources",
                json=body,
                headers=headers,
            )
            assert replay.status_code == 202, replay.text
            replayed = replay.json()
            assert accepted["replayed"] is False
            assert replayed["replayed"] is True
            assert replayed["resource_id"] == accepted["resource_id"]
            assert replayed["operation_id"] == accepted["operation_id"]
            assert {**replayed, "replayed": False} == accepted
            resource_id, operation_id = (
                UUID(accepted["resource_id"]),
                UUID(accepted["operation_id"]),
            )
            with Session(postgres_engine) as session:
                operation_count = (
                    session.query(ResourceOperationRow).filter_by(resource_id=resource_id).count()
                )
                assert operation_count == 1
            # Simulate a worker process stopping after the effect but before its completion write.
            initial_worker = ExecuteResourceOperationJob(
                queue,
                {"local": provider},
                PostgresResourceEffectGuard(database),
                OperationRetryPolicy(),
                SecureDatabaseCredentialGenerator(),
            )
            job = asyncio.run(initial_worker._claim_operation())
            assert job is not None and job.resource_id == resource_id
            endpoint = asyncio.run(provider.provision(job))
            with Session(postgres_engine) as session, session.begin():
                session.get(ResourceOperationRow, operation_id).claim_expires_at = datetime.now(
                    UTC
                ) - timedelta(seconds=1)
            restarted_queue = SQLAlchemyResourceExecutionRepository(
                async_sessionmaker(database, expire_on_commit=False),
                installation,
                cipher,
                "acceptance",
            )
            restarted = ExecuteResourceOperationJob(
                restarted_queue,
                {"local": provider},
                PostgresResourceEffectGuard(database),
                OperationRetryPolicy(),
                SecureDatabaseCredentialGenerator(),
            )
            assert asyncio.run(restarted.execute())
            resource_response = client.get(
                f"/api/v1/projects/{project['project_id']}/resources/{resource_id}", headers=headers
            )
            assert resource_response.status_code == 200, resource_response.text
            view = resource_response.json()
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
            asyncio.run(
                ReconcileResourceProvidersJob(
                    restarted_queue, {"local": provider}, installation
                ).execute()
            )
            assert asyncio.run(restarted.execute())
            connection = client.post(
                f"/api/v1/projects/{project['project_id']}/resources/{resource_id}/connection",
                headers=headers,
            )
            assert connection.status_code == 200
            assert "no-store" in connection.headers["cache-control"]
            assert (
                foreign_client.post(
                    f"/api/v1/projects/{project['project_id']}/resources/{resource_id}/connection",
                    headers=foreign_headers,
                ).status_code
                == 403
            )
            assert (
                foreign_client.get(
                    f"/api/v1/projects/{project['project_id']}/resources/{resource_id}",
                    headers=foreign_headers,
                ).status_code
                == 403
            )
            assert (
                foreign_client.delete(
                    f"/api/v1/projects/{project['project_id']}/resources/{resource_id}",
                    headers=foreign_headers,
                ).status_code
                == 403
            )
            assert (
                foreign_client.post(
                    f"/api/v1/projects/{project['project_id']}/resources/{resource_id}/renew",
                    headers=foreign_headers,
                    json={
                        "expected_revision": view["revision"],
                        "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
                    },
                ).status_code
                == 403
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
                    f"/api/v1/projects/{project['project_id']}/resources/{resource_id}/renew",
                    json=renewal,
                    headers=headers,
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/v1/projects/{project['project_id']}/resources/{resource_id}/renew",
                    json=renewal,
                    headers=headers,
                ).status_code
                == 409
            )
            if cleanup_reason == "expiry":
                with Session(postgres_engine) as session, session.begin():
                    row = session.get(ResourceRow, resource_id)
                    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
                assert asyncio.run(ExpireResourceLeasesJob(restarted_queue).execute()) == 1
                assert asyncio.run(restarted.execute())
            deletion = client.delete(
                f"/api/v1/projects/{project['project_id']}/resources/{resource_id}", headers=headers
            )
            assert deletion.status_code == 202
            deleted = deletion.json()
            deletion_replay = client.delete(
                f"/api/v1/projects/{project['project_id']}/resources/{resource_id}",
                headers=headers,
            )
            assert deletion_replay.status_code == 202, deletion_replay.text
            replayed_delete = deletion_replay.json()
            assert deleted["replayed"] is (cleanup_reason == "expiry")
            assert replayed_delete["replayed"] is True
            assert replayed_delete["resource_id"] == deleted["resource_id"]
            assert replayed_delete["operation_id"] == deleted["operation_id"]
            assert {**replayed_delete, "replayed": deleted["replayed"]} == deleted
            if cleanup_reason == "explicit":
                assert asyncio.run(restarted.execute())
            resource_response = client.get(
                f"/api/v1/projects/{project['project_id']}/resources/{resource_id}", headers=headers
            )
            assert resource_response.status_code == 200, resource_response.text
            assert resource_response.json()["status"] == "deleted", resource_response.text
            assert asyncio.run(provider.discover(installation)) == ()
            with pytest.raises(psycopg.OperationalError):
                psycopg.connect(secret, connect_timeout=1)
            with Session(postgres_engine) as session:
                assert session.get(ReservationRow, resource_id).released_at is not None
                assert session.get(ResourceSecretRow, resource_id) is None
            replay = client.post(
                f"/api/v1/projects/{project['project_id']}/resources",
                json=body,
                headers=headers,
            )
            assert replay.status_code == 202, replay.text
            assert replay.json()["resource_id"] == accepted["resource_id"]
            assert replay.json()["operation_id"] == accepted["operation_id"]
            assert replay.json()["replayed"] is True
            assert replay.json()["status"] == "succeeded"
    finally:
        if job is not None:
            asyncio.run(provider.delete(job))
        daemon.close()
        asyncio.run(database.dispose())
