"""Opt-in disposable Compose acceptance; requires prebuilt acceptance image tags.

Run explicitly through pytest with PLATFORM_RUN_PACKAGED_ACCEPTANCE=1 and an explicitly permitted
PLATFORM_TEST_DOCKER_URL Unix socket. Uses a free local API port;
Compose fails safely if it is occupied. Removes only its unique project and
installation-labeled resource objects. Never prints generated credentials.
Only the disposable test worker receives access to the explicitly selected Docker socket.
"""

import base64
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import docker
import httpx
import pytest


def acceptance_environment(socket):
    allowed = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "SYSTEMROOT")
    return {**{key: os.environ[key] for key in allowed if key in os.environ}, "DOCKER_HOST": socket}


def test_packaged_environment_excludes_developer_context(monkeypatch):
    monkeypatch.setenv("DOCKER_CONTEXT", "unintended-server")
    monkeypatch.setenv("COMPOSE_FILE", "unintended.yaml")
    monkeypatch.setenv("DATABASE_URL", "synthetic-do-not-inherit")
    environment = acceptance_environment("unix:///tmp/acceptance.sock")
    assert environment["DOCKER_HOST"] == "unix:///tmp/acceptance.sock"
    assert not {"DOCKER_CONTEXT", "COMPOSE_FILE", "DATABASE_URL"} & environment.keys()


@pytest.mark.skipif(
    os.environ.get("PLATFORM_RUN_PACKAGED_ACCEPTANCE") != "1",
    reason="Explicit packaged acceptance opt-in required",
)
def test_packaged_stack():
    root = Path(__file__).resolve().parents[2]
    docker_url = os.environ.get("PLATFORM_TEST_DOCKER_URL", "")
    if not docker_url.startswith("unix://"):
        raise SystemExit("Explicit PLATFORM_TEST_DOCKER_URL Unix socket is required")
    project = "devops-hub-test-" + uuid.uuid4().hex[:12]
    installation = str(uuid.uuid4())
    with socket.socket() as port_probe:
        port_probe.bind(("127.0.0.1", 0))
        api_port = port_probe.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="hub-packaged-") as scratch:
        path = Path(scratch)
        path.chmod(0o700)
        password = secrets.token_hex(24)
        worker_database_password = secrets.token_hex(24)
        worker_migration_password = secrets.token_hex(24)
        rabbitmq_password = secrets.token_hex(24)
        values = {
            "postgres_password": password,
            "rabbitmq_password": rabbitmq_password,
            "platform_database_url": f"postgresql+psycopg://platform:{password}@postgres:5432/platform",
            "worker_database_password": worker_database_password,
            "worker_database_url": (
                f"postgresql+psycopg://worker_runtime:{worker_database_password}"
                "@postgres:5432/worker"
            ),
            "worker_migration_password": worker_migration_password,
            "worker_migration_database_url": (
                f"postgresql+psycopg://worker_migrator:{worker_migration_password}"
                "@postgres:5432/worker"
            ),
            "platform_token_pepper": secrets.token_hex(48),
            "platform_installation_id": installation,
            "platform_resource_encryption_key": base64.urlsafe_b64encode(os.urandom(32)).decode(),
            "platform_resource_key_id": "acceptance",
            "platform_metrics_token": secrets.token_hex(48),
        }
        login_password = secrets.token_hex(24)
        env = acceptance_environment(docker_url)
        env["ACCEPTANCE_PASSWORD"] = login_password
        docker_socket_gid = str(Path(docker_url.removeprefix("unix://")).stat().st_gid)
        # Docker Desktop exposes the host socket inside its Linux VM as root:root,
        # while native Linux preserves the daemon socket's host group.
        docker_socket_group = "0" if sys.platform == "darwin" else docker_socket_gid
        env.update(
            {
                "POSTGRES_DB": "platform",
                "POSTGRES_USER": "platform",
                "COMPOSE_PROFILES": "infrastructure",
                "POSTGRES_PASSWORD": password,
                "DATABASE_URL": values["platform_database_url"],
                "BACKEND_ENVIRONMENT": "local",
                "BACKEND_TOKEN_PEPPER": values["platform_token_pepper"],
                "BACKEND_INSTALLATION_ID": installation,
                "BACKEND_RESOURCE_KEY": values["platform_resource_encryption_key"],
                "BACKEND_RESOURCE_KEY_ID": "acceptance",
                "BACKEND_DOCKER_URL": "unix:///var/run/docker.sock",
                "BACKEND_POSTGRES_IMAGE": "postgres:16",
                "BACKEND_POSTGRES_VERSION": "16",
                "BACKEND_ADVERTISED_HOST": "127.0.0.1",
                "BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED": "false",
                "BACKEND_LOCAL_PROVIDER_ENABLED": "true",
                "BACKEND_LOCAL_TARGET_MAX_RESOURCES": "10",
                "BACKEND_LOCAL_TARGET_MAX_CPU_MILLIS": "10000",
                "BACKEND_LOCAL_TARGET_MAX_MEMORY_BYTES": "10737418240",
                "BACKEND_LOCAL_TARGET_MAX_STORAGE_BYTES": "107374182400",
                "BACKEND_OPA_URL": "http://opa:8181",
                # This packaged stack exercises local authentication without
                # enabling the optional GitHub OAuth integration.
                "BACKEND_GITHUB_CALLBACK_URL": "",
                "BACKEND_GITHUB_API_URL": "https://api.github.com",
                "API_TITLE": "Ownlayer API",
                "API_VERSION": "0.1.0",
                "API_DESCRIPTION": "Ownlayer packaged acceptance settings",
                "API_OPENAPI_URL": "/openapi.json",
                "API_DOCS_URL": "/docs",
                "API_REDOC_URL": "/redoc",
                "API_COOKIE_SECURE": "false",
                "API_ALLOWED_ORIGINS": json.dumps([f"http://127.0.0.1:{api_port}"]),
                "API_TRUSTED_HOSTS": "[]",
                "API_METRICS_TOKEN": values["platform_metrics_token"],
                "DATABASE_CONNECT_TIMEOUT": "3",
                "DATABASE_POOL_SIZE": "5",
                "DATABASE_MAX_OVERFLOW": "5",
                "DATABASE_POOL_TIMEOUT": "30",
                "DATABASE_POOL_RECYCLE_SECONDS": "1800",
                "WORKER_DATABASE_URL": values["worker_database_url"],
                "WORKER_MIGRATION_DATABASE_URL": values["worker_migration_database_url"],
                "TASKIQ_AMQP_URL": f"amqp://ownlayer:{rabbitmq_password}@rabbitmq:5672/%2f",
                "TASKIQ_QUEUE_NAME": "devops-hub:tasks",
                "TASKIQ_PREFETCH_COUNT": "10",
                "TASKIQ_RESULT_RETRY_LIMIT": "5",
                "TASKIQ_RESULT_RETRY_DELAY_SECONDS": "5",
                "TASKIQ_OUTBOX_BATCH_SIZE": "100",
                "TASKIQ_OUTBOX_LEASE_SECONDS": "60",
                "TASKIQ_OUTBOX_RETRY_DELAY_SECONDS": "5",
                "TASKIQ_RECOVERY_REARM_SECONDS": "300",
                "TASKIQ_RETRY_COUNT": "5",
                "TASKIQ_RETRY_DELAY_SECONDS": "5",
                "TASKIQ_RETRY_MAX_DELAY_SECONDS": "120",
                "API_PORT": str(api_port),
                "API_IMAGE": "ownlayer/api:local",
                "WORKER_IMAGE": "ownlayer/worker:local",
                "OPA_IMAGE": "ownlayer/opa:local",
                "POSTGRES_IMAGE": "postgres:16.6",
                "RABBITMQ_IMAGE": "rabbitmq:4.2-management-alpine",
                "RABBITMQ_DEFAULT_USER": "ownlayer",
                "RABBITMQ_DEFAULT_PASS": rabbitmq_password,
            }
        )
        docker_cli = ["docker", "--host", docker_url]
        rendered = subprocess.run(
            [
                *docker_cli,
                "compose",
                "-p",
                project,
                "--project-directory",
                str(path),
                "--env-file",
                "/dev/null",
                "-f",
                str(root / "compose.yaml"),
                "config",
                "--no-env-resolution",
                "--format",
                "json",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if rendered.returncode:
            raise RuntimeError(
                "Cannot render isolated acceptance Compose model; private output suppressed"
            )
        model = json.loads(rendered.stdout)

        def direct_environment(*prefixes):
            return {name: "${" + name + "}" for name in env if name.startswith(prefixes)}

        model["services"]["postgres"]["environment"] = {
            name: "${" + name + "}"
            for name in ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD")
        }
        model["services"]["migrate"]["environment"] = direct_environment("DATABASE_")
        model["services"]["api"]["environment"] = direct_environment(
            "API_", "BACKEND_", "DATABASE_"
        )
        model["services"]["worker"]["environment"] = {
            **direct_environment("BACKEND_", "DATABASE_", "TASKIQ_"),
            "WORKER_ROLE": "application",
        }
        for name, role in (
            ("scheduler", "application"),
            ("provisioning-scheduler", "provisioning"),
        ):
            model["services"][name]["environment"] = {
                **direct_environment("TASKIQ_"),
                "WORKER_ROLE": role,
            }
        model["services"]["outbox-relay"]["environment"] = direct_environment(
            "DATABASE_", "TASKIQ_"
        )
        model["services"]["provisioning-worker"]["environment"] = {
            **direct_environment(
                "DATABASE_", "TASKIQ_", "AWS_", "BACKEND_CUSTOMER_SERVER_", "BACKEND_TERRAFORM_"
            ),
            "WORKER_ROLE": "provisioning",
        }
        model["services"]["worker-migrate"]["environment"] = {
            "WORKER_DATABASE_URL": "${WORKER_MIGRATION_DATABASE_URL}"
        }
        model["services"]["server-verification-result-relay"]["environment"] = {
            **direct_environment("TASKIQ_"),
            "WORKER_DATABASE_URL": "${WORKER_DATABASE_URL}",
        }
        result_consumer_environment = direct_environment("BACKEND_", "DATABASE_", "TASKIQ_")
        result_consumer_environment.update(
            {
                "BACKEND_INSTALLATION_ID": "",
                "BACKEND_RESOURCE_KEY": "",
                "BACKEND_SERVER_VERIFICATION_EXECUTION_ENABLED": "false",
            }
        )
        model["services"]["backend-result-consumer"]["environment"] = result_consumer_environment
        assert result_consumer_environment["BACKEND_RESOURCE_KEY"] == ""
        assert result_consumer_environment["BACKEND_INSTALLATION_ID"] == ""
        # The acceptance project is isolated on the Docker network and never
        # connects through the host. Do not claim the developer PostgreSQL port.
        model["services"]["postgres"].pop("ports", None)
        assert "ports" not in model["services"]["postgres"]
        assert "ports" not in model["services"]["rabbitmq"]
        # Use the packaged Taskiq worker with the explicitly selected Docker
        # socket; RabbitMQ remains private to this isolated Compose project.
        model["services"]["worker"]["volumes"] = [
            {
                "type": "bind",
                "source": docker_url.removeprefix("unix://"),
                "target": "/var/run/docker.sock",
            }
        ]
        model["services"]["worker"]["group_add"] = [docker_socket_group]
        assert model["services"]["worker"]["group_add"] == [docker_socket_group]
        api_image = os.environ.get("PLATFORM_TEST_API_IMAGE", "ownlayer/api:local")
        worker_image = os.environ.get("PLATFORM_TEST_WORKER_IMAGE", "ownlayer/worker:local")
        opa_image = os.environ.get("PLATFORM_TEST_OPA_IMAGE", "ownlayer/opa:local")
        for name, service in model["services"].items():
            service.pop("build", None)
            service["pull_policy"] = "missing"
            if name in {"migrate", "api"}:
                service["image"] = api_image
            if name in {
                "worker",
                "scheduler",
                "outbox-relay",
                "provisioning-worker",
                "provisioning-scheduler",
                "server-verification-result-relay",
            }:
                service["image"] = worker_image
            if name == "backend-result-consumer":
                service["image"] = api_image
            if name == "opa":
                service["image"] = opa_image
        for name in ("migrate", "api"):
            assert model["services"][name]["image"] == api_image
        for name in (
            "worker",
            "scheduler",
            "outbox-relay",
            "provisioning-worker",
            "provisioning-scheduler",
            "server-verification-result-relay",
        ):
            assert model["services"][name]["image"] == worker_image
        assert model["services"]["backend-result-consumer"]["image"] == api_image
        assert model["services"]["opa"]["image"] == opa_image
        override = path / "compose.json"
        override.write_text(json.dumps(model))
        override.chmod(0o600)
        compose = [
            *docker_cli,
            "compose",
            "-p",
            project,
            "--project-directory",
            str(path),
            "-f",
            str(override),
        ]

        def run(args, check=True):
            result = subprocess.run(
                args, cwd=path, env=env, text=True, capture_output=True, check=False
            )
            if check and result.returncode:
                # Commands carry no credential values; provider/SQL response bodies stay private.
                detail = result.stderr[-3000:]
                if "up" in args:
                    migration_logs = subprocess.run(
                        compose + ["logs", "--no-color", "migrate"],
                        cwd=path,
                        env=env,
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    detail += "\n" + migration_logs.stdout[-3000:]
                    for migration in daemon.containers.list(
                        all=True,
                        filters={
                            "label": [
                                "com.docker.compose.project=" + project,
                                "com.docker.compose.service=migrate",
                            ]
                        },
                    ):
                        detail += "\n" + f"{migration.name}: {migration.status}"
                        detail += "\n" + migration.logs(tail=80).decode(errors="replace")
                for private_value in [*values.values(), login_password]:
                    detail = detail.replace(private_value, "[REDACTED]")
                print(detail)
                raise RuntimeError("Packaged check command failed: " + " ".join(args[:7]))
            return result.stdout.strip()

        daemon = docker.DockerClient(base_url=docker_url)
        try:
            run(
                compose
                + [
                    "up",
                    "-d",
                    "--no-build",
                    "--wait",
                    "--wait-timeout",
                    "90",
                    "postgres",
                    "rabbitmq",
                ]
            )
            postgres = run(compose + ["ps", "-q", "postgres"])
            database_setup = subprocess.run(
                [
                    *docker_cli,
                    "exec",
                    "-i",
                    postgres,
                    "psql",
                    "--set=ON_ERROR_STOP=1",
                    "--username=platform",
                    "--dbname=platform",
                ],
                cwd=path,
                env=env,
                input=(
                    f"CREATE ROLE worker_runtime LOGIN PASSWORD '{worker_database_password}';\n"
                    f"CREATE ROLE worker_migrator LOGIN PASSWORD '{worker_migration_password}';\n"
                    "CREATE DATABASE worker OWNER worker_migrator;\n"
                    "GRANT CONNECT ON DATABASE worker TO worker_runtime;\n"
                    "\\connect worker\n"
                    "GRANT USAGE ON SCHEMA public TO worker_runtime;\n"
                    "ALTER DEFAULT PRIVILEGES FOR ROLE worker_migrator IN SCHEMA public "
                    "GRANT ALL ON TABLES TO worker_runtime;\n"
                    "ALTER DEFAULT PRIVILEGES FOR ROLE worker_migrator IN SCHEMA public "
                    "GRANT ALL ON SEQUENCES TO worker_runtime;\n"
                ),
                capture_output=True,
                text=True,
                check=False,
            )
            if database_setup.returncode:
                raise RuntimeError("Isolated Worker database setup failed")
            run(
                compose
                + [
                    "up",
                    "-d",
                    "--no-build",
                    "--wait",
                    "--wait-timeout",
                    "90",
                    "postgres",
                    "rabbitmq",
                    "api",
                    "worker",
                    "scheduler",
                    "outbox-relay",
                    "provisioning-worker",
                    "provisioning-scheduler",
                    "server-verification-result-relay",
                    "backend-result-consumer",
                ]
            )
            image_assets = subprocess.run(
                [
                    *docker_cli,
                    "run",
                    "--rm",
                    "--entrypoint",
                    "python",
                    worker_image,
                    "-c",
                    "from pathlib import Path; assert all(Path(path).is_file() for path in ("
                    "'/app/worker/templates/terraform/aws-customer-vps/1.0.0/main.tf', "
                    "'/app/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml'))",
                ],
                cwd=path,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if image_assets.returncode:
                raise RuntimeError("The packaged Worker image is missing customer templates")
            runtime_image = api_image
            customer_assets = subprocess.run(
                [
                    *docker_cli,
                    "run",
                    "--rm",
                    "--entrypoint",
                    "python",
                    runtime_image,
                    "-c",
                    "from pathlib import Path; import worker; "
                    "import shutil; root = Path(worker.__file__).parent; "
                    "assert all(not (root / path).exists() for path in ("
                    "'templates/terraform/aws-customer-vps/1.0.0/main.tf', "
                    "'templates/ansible/customer-vps/1.0.0/configure_docker.yml')); "
                    "assert all(shutil.which(name) is None for name in "
                    "('terraform', 'ansible-playbook', 'ssh'))",
                ],
                cwd=path,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if customer_assets.returncode:
                raise RuntimeError(
                    "The API image unexpectedly contains customer tooling or templates"
                )
            infrastructure_tools = subprocess.run(
                [
                    *docker_cli,
                    "run",
                    "--rm",
                    "--entrypoint",
                    "python",
                    worker_image,
                    "-c",
                    "import shutil; assert all(shutil.which(name) for name in "
                    "('terraform', 'ansible-playbook', 'ssh'))",
                ],
                cwd=path,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if infrastructure_tools.returncode:
                raise RuntimeError("The Worker image is missing required execution tools")
            api = run(compose + ["ps", "-q", "api"])
            seed_fixture = r"""
import asyncio, json, os
from uuid import uuid4
from api.composition import make_api_container
from hub.infra.persistence.organizations.models import (
    OrganizationMembershipRow,
    OrganizationRow,
)
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import ProjectQuotaConfiguration
from hub.infra.persistence.projects.models import ProjectMembershipRow
from hub.infra.persistence.projects.repository import SQLAlchemyProjectRepository
from hub.infra.persistence.resources.repository import SQLAlchemyResourceRepository
from identity.application.users.create_user import CreateUserCommand
from identity.contracts import IdentityFacade
from backend_settings import BackendSettings
from shared.db.settings import DatabaseSettings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


async def seed():
    container = make_api_container(BackendSettings(), DatabaseSettings())
    try:
        async with container() as request_scope:
            password = os.environ["ACCEPTANCE_PASSWORD"]
            identity = await request_scope.get(IdentityFacade)
            created_user = await identity.execute_internal(
                CreateUserCommand(username="demo", password=password)
            )
            if created_user.is_fail:
                raise created_user.failure.error
            user_id = created_user.value.user_id
            organization_id = uuid4()
            sessions = await request_scope.get(async_sessionmaker[AsyncSession])
            project = Project.register(
                project_id=uuid4(),
                organization_id=organization_id,
                name=ProjectName("demo"),
                environment_names=Project.validate_environment_names(("dev",)),
                environment_ids=(uuid4(),),
            )
            async with sessions() as session, session.begin():
                session.add(OrganizationRow(id=organization_id, name="demo"))
                await session.flush()
                session.add(
                    OrganizationMembershipRow(
                        organization_id=organization_id,
                        user_id=user_id,
                        role="owner",
                        active=True,
                    )
                )
                await SQLAlchemyProjectRepository(session).add(project)
                await SQLAlchemyResourceRepository(session).initialize_project_quota(
                    project.id, ProjectQuotaConfiguration().default_capacity
                )
                session.add(
                    ProjectMembershipRow(
                        organization_id=organization_id,
                        project_id=project.id,
                        user_id=user_id,
                        role="admin",
                    )
                )
        print(
            json.dumps({"project_id": str(project.id), "user_id": str(user_id)})
        )
    finally:
        await container.close()


asyncio.run(seed())
            """
            seeded = subprocess.run(
                [
                    *docker_cli,
                    "exec",
                    "--env",
                    "ACCEPTANCE_PASSWORD",
                    "-i",
                    api,
                    "python",
                    "-",
                ],
                cwd=path,
                env=env,
                text=True,
                input=seed_fixture,
                capture_output=True,
                check=False,
            )
            if seeded.returncode:
                detail = seeded.stderr[-3000:]
                for private_value in [*values.values(), login_password]:
                    detail = detail.replace(private_value, "[REDACTED]")
                raise RuntimeError("Packaged identity fixture setup failed:\n" + detail)
            identifiers = json.loads(seeded.stdout.strip().splitlines()[-1])
            project_id = identifiers["project_id"]
            probe_fixture = r"""
import asyncio, secrets
from uuid import uuid4
from sqlalchemy.ext.asyncio import AsyncSession
from worker.jobs.resources.contracts import (
    DatabaseCredentials,
    DatabaseExecutionClaim,
)
from worker.providers.docker.postgres import (
    DockerPostgresProvider,
)
from hub.infra.persistence.resources.models import QuotaBudgetRow
from hub.domain.resources.specification import DatabaseSpecification
from backend_settings import BackendSettings
from shared.db.settings import DatabaseSettings
from shared.db.engine import create_async_database_engine


async def probe():
    backend_settings = BackendSettings()
    database_settings = DatabaseSettings()
    if backend_settings.installation_id is None or backend_settings.resource_key is None:
        raise RuntimeError("Acceptance target configuration is incomplete")
    engine = create_async_database_engine(
        database_settings.database_url.get_secret_value(),
        database_settings.database_connect_timeout,
    )
    try:
        job = DatabaseExecutionClaim(
            uuid4(),
            uuid4(),
            backend_settings.installation_id,
            1,
            uuid4(),
            "provision",
            "local",
            DatabaseSpecification(
                "postgres", "16", "local", "small", 500, 536870912, 1024**3
            ),
            DatabaseCredentials(
                "verify_user",
                "verify_db",
                secrets.token_urlsafe(32),
                secrets.token_urlsafe(32),
            ),
        )
        provider = DockerPostgresProvider(
            backend_settings.docker_url,
            backend_settings.postgres_image,
                backend_settings.postgres_version,
            backend_settings.advertised_host,
        )
        try:
            await provider.provision(job)
            await provider.provision(job)
        finally:
            observation = await provider.delete(job)
            if not observation.absent:
                raise RuntimeError("Owned target probe cleanup incomplete")
        async with AsyncSession(engine) as session, session.begin():
            session.add(
                QuotaBudgetRow(
                    scope="target",
                    scope_id="local",
                    max_resources=3,
                    max_cpu_millis=1500,
                    max_memory_bytes=1610612736,
                    max_storage_bytes=3221225472,
                )
            )
    finally:
        await engine.dispose()


asyncio.run(probe())
            """
            checked_probe = subprocess.run(
                compose
                + [
                    "run",
                    "--rm",
                    "--no-deps",
                    "-T",
                    "worker",
                    "python",
                    "-",
                ],
                cwd=path,
                env=env,
                text=True,
                input=probe_fixture,
                capture_output=True,
                check=False,
            )
            if checked_probe.returncode:
                detail = checked_probe.stderr[-3000:]
                for private_value in [*values.values(), login_password]:
                    detail = detail.replace(private_value, "[REDACTED]")
                raise RuntimeError("Owned local-target probe failed:\n" + detail)
            with httpx.Client(
                base_url=f"http://127.0.0.1:{api_port}", timeout=10, trust_env=False
            ) as client:
                assert client.get("/health/ready").status_code == 200
                headers = {"Origin": f"http://127.0.0.1:{api_port}"}
                response = client.post(
                    "/api/v1/auth/login",
                    json={
                        "username": "demo",
                        "password": login_password,
                    },
                    headers=headers,
                )
                assert response.status_code == 200, (
                    "Packaged browser login failed: "
                    + str(response.status_code)
                    + " "
                    + response.text[:500]
                )
                headers["X-CSRF-Token"] = response.json()["csrf_token"]
                projects = client.get("/api/v1/projects").json()
                command = {
                    "environment_id": projects["items"][0]["environments"][0]["id"],
                    "display_name": "packaged-db",
                    "template_id": "postgres",
                    "version": "16",
                    "target_id": "local",
                    "size_id": "small",
                    "ttl_seconds": 3600,
                }
                response = client.post(
                    f"/api/v1/projects/{project_id}/resources",
                    json=command,
                    headers=dict(headers, **{"Idempotency-Key": "packaged-demo"}),
                )
                assert response.status_code == 202, "Packaged resource request failed"
                resource = response.json()["resource_id"]
                operation = response.json()["operation_id"]
                terminal_operation = None
                with client.stream(
                    "GET",
                    f"/api/v1/projects/{project_id}/resource-operations/{operation}/events",
                    headers=headers,
                    timeout=90,
                ) as events:
                    assert events.status_code == 200, "Packaged operation SSE request failed"
                    assert events.headers.get("content-type", "").startswith("text/event-stream")
                    for line in events.iter_lines():
                        if line.startswith("data: "):
                            snapshot = json.loads(line.removeprefix("data: "))
                            if snapshot.get("status") in {"succeeded", "failed", "cancelled"}:
                                terminal_operation = snapshot
                                break
                if terminal_operation is None or terminal_operation.get("status") != "succeeded":
                    print(
                        "Packaged sanitized operation snapshot:",
                        json.dumps(terminal_operation),
                    )
                    print(
                        "Packaged sanitized worker events:",
                        run(
                            compose + ["logs", "--tail", "20", "worker", "outbox-relay"],
                            check=False,
                        ),
                    )
                assert (
                    terminal_operation is not None
                    and terminal_operation.get("status") == "succeeded"
                ), "Packaged worker operation did not succeed through SSE"
                data = client.get(f"/api/v1/projects/{project_id}/resources/" + resource).json()
                assert data.get("status") == "ready", "Packaged worker did not provision"
                assert (
                    client.post(
                        f"/api/v1/projects/{project_id}/resources/" + resource + "/connection",
                        headers=headers,
                    ).status_code
                    == 200
                )
                assert (
                    client.delete(
                        f"/api/v1/projects/{project_id}/resources/" + resource, headers=headers
                    ).status_code
                    == 202
                )
                for _ in range(40):
                    data = client.get(f"/api/v1/projects/{project_id}/resources/" + resource).json()
                    if data.get("status") == "deleted":
                        break
                    time.sleep(0.5)
                assert data.get("status") == "deleted", "Packaged worker cleanup incomplete"
            print(
                "PACKAGED ACCEPTANCE PASSED: migrations, nonroot API, API cookie/CSRF, "
                "internal account, provider probe, worker request/SSE/ready/connection/deletion."
            )
        finally:
            owned = {
                "label": [
                    "devops-hub.managed=true",
                    "devops-hub.installation=" + installation,
                ]
            }
            for item in daemon.containers.list(all=True, filters=owned):
                item.remove(force=True, v=True)
            for item in daemon.volumes.list(filters=owned):
                item.remove(force=True)
            run(compose + ["down", "--volumes", "--remove-orphans"], check=False)
            daemon.close()
