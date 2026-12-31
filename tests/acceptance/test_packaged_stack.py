"""Opt-in disposable Compose acceptance; requires prebuilt acceptance image tags.

Run explicitly through pytest with PLATFORM_RUN_PACKAGED_ACCEPTANCE=1 and an explicitly permitted
PLATFORM_TEST_DOCKER_URL Unix socket. Uses a free local API port;
Compose fails safely if it is occupied. Removes only its unique project and
installation-labeled resource objects. Never prints generated credentials.
Uses the explicitly selected Docker socket for its isolated Compose project; no socket is mounted
into an application container.
"""

import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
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
        execution_token = secrets.token_urlsafe(48)
        credential_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
        test_host_key = base64.b64encode(b"packaged-acceptance-ssh-host-key").decode()
        test_host_fingerprint = "SHA256:" + base64.b64encode(
            hashlib.sha256(base64.b64decode(test_host_key)).digest()
        ).decode().rstrip("=")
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
            "customer_server_credential_key": credential_key,
            "customer_server_credential_key_id": "acceptance-server-key",
            "worker_execution_token": execution_token,
            "platform_metrics_token": secrets.token_hex(48),
        }
        login_password = secrets.token_hex(24)
        env = acceptance_environment(docker_url)
        env["ACCEPTANCE_PASSWORD"] = login_password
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
                "BACKEND_RESOURCE_KEY_ID": "acceptance",
                "BACKEND_DOCKER_URL": "unix:///tmp/not-mounted.sock",
                "BACKEND_POSTGRES_IMAGE": "postgres:16",
                "BACKEND_POSTGRES_VERSION": "16",
                "BACKEND_ADVERTISED_HOST": "127.0.0.1",
                "BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED": "true",
                "BACKEND_SERVER_VERIFICATION_EXECUTION_ENABLED": "true",
                "BACKEND_LOCAL_PROVIDER_ENABLED": "false",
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
                "WORKER_SERVER_VERIFICATION_ENABLED": "true",
                "WORKER_SERVER_VERIFICATION_ENVIRONMENT": "local",
                "WORKER_SERVER_VERIFICATION_BACKEND_CONTEXT_URL": (
                    "http://internal-execution-api:8081"
                ),
                "WORKER_SERVER_VERIFICATION_BACKEND_CONTEXT_TOKEN": execution_token,
                "BACKEND_WORKER_EXECUTION_TOKEN": execution_token,
                "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY": credential_key,
                "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID": "acceptance-server-key",
                "TASKIQ_COMMAND_AMQP_URL": (
                    f"amqp://command-publisher:{rabbitmq_password}@rabbitmq:5672/%2f"
                ),
                "TASKIQ_WORKER_AMQP_URL": (
                    f"amqp://command-worker:{rabbitmq_password}@rabbitmq:5672/%2f"
                ),
                "TASKIQ_PROVISIONING_WORKER_AMQP_URL": (
                    f"amqp://provisioning-worker:{rabbitmq_password}@rabbitmq:5672/%2f"
                ),
                "TASKIQ_RESULT_AMQP_URL": (
                    f"amqp://result-publisher:{rabbitmq_password}@rabbitmq:5672/%2f"
                ),
                "TASKIQ_RESULT_CONSUMER_AMQP_URL": (
                    f"amqp://result-consumer:{rabbitmq_password}@rabbitmq:5672/%2f"
                ),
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
            **direct_environment("BACKEND_", "WORKER_DATABASE_", "TASKIQ_"),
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
        model["services"]["command-relay"]["environment"] = direct_environment(
            "DATABASE_", "TASKIQ_"
        )
        model["services"]["provisioning-worker"]["environment"] = {
            **direct_environment(
                "WORKER_DATABASE_",
                "TASKIQ_",
                "AWS_",
                "BACKEND_CUSTOMER_SERVER_",
                "BACKEND_TERRAFORM_",
                "BACKEND_WORKER_EXECUTION_",
                "WORKER_SERVER_VERIFICATION_",
            ),
            "WORKER_ROLE": "provisioning",
        }
        fake_ssh_dir = path / "fake-ssh"
        fake_ssh_dir.mkdir(mode=0o700)
        fake_commands = {
            "ssh-keygen": (
                "#!/bin/sh\nprintf '%s\\n' 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA acceptance'\n"
            ),
            "ssh-keyscan": (
                "#!/bin/sh\nprintf '%s\\n' "
                + json.dumps(f"8.8.8.8 ssh-ed25519 {test_host_key}")
                + "\n"
            ),
            "ssh": (
                "#!/bin/sh\nprintf '%b\\n' "
                + json.dumps("Linux\tdebian\t12\tx86_64\t2\t1073741824\t5368709120\tDocker 27")
                + "\n"
            ),
        }
        for name, content in fake_commands.items():
            command = fake_ssh_dir / name
            command.write_text(content)
            command.chmod(0o700)
        model["services"]["provisioning-worker"]["volumes"] = [
            {
                "type": "bind",
                "source": str(fake_ssh_dir / name),
                "target": f"/usr/bin/{name}",
                "read_only": True,
            }
            for name in fake_commands
        ]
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
                "BACKEND_SERVER_VERIFICATION_EXECUTION_ENABLED": "true",
            }
        )
        model["services"]["backend-result-consumer"]["environment"] = result_consumer_environment
        assert result_consumer_environment["BACKEND_RESOURCE_KEY"] == ""
        assert result_consumer_environment["BACKEND_INSTALLATION_ID"] == ""
        model["services"]["internal-execution-api"]["environment"] = direct_environment(
            "BACKEND_", "DATABASE_"
        )
        # The acceptance project is isolated on the Docker network and never
        # connects through the host. Do not claim the developer PostgreSQL port.
        model["services"]["postgres"].pop("ports", None)
        assert "ports" not in model["services"]["postgres"]
        assert "ports" not in model["services"]["rabbitmq"]
        api_image = os.environ.get("PLATFORM_TEST_API_IMAGE", "ownlayer/api:local")
        worker_image = os.environ.get("PLATFORM_TEST_WORKER_IMAGE", "ownlayer/worker:local")
        opa_image = os.environ.get("PLATFORM_TEST_OPA_IMAGE", "ownlayer/opa:local")
        for name, service in model["services"].items():
            service.pop("build", None)
            service["pull_policy"] = "missing"
            if name in {"migrate", "api", "command-relay", "rabbitmq-permissions"}:
                service["image"] = api_image
            if name in {
                "worker",
                "worker-migrate",
                "scheduler",
                "provisioning-worker",
                "provisioning-scheduler",
                "server-verification-result-relay",
            }:
                service["image"] = worker_image
            if name == "backend-result-consumer":
                service["image"] = api_image
            if name == "opa":
                service["image"] = opa_image
        for name in ("migrate", "api", "command-relay", "rabbitmq-permissions"):
            assert model["services"][name]["image"] == api_image
        for name in (
            "worker",
            "worker-migrate",
            "scheduler",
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
                    for service in ("migrate", "worker-migrate"):
                        migration_logs = subprocess.run(
                            compose + ["logs", "--no-color", service],
                            cwd=path,
                            env=env,
                            text=True,
                            capture_output=True,
                            check=False,
                        )
                        detail += "\n" + migration_logs.stdout[-3000:]
                    for service in (
                        "migrate",
                        "worker-migrate",
                        "rabbitmq",
                        "rabbitmq-permissions",
                        "command-relay",
                        "scheduler",
                        "worker",
                        "provisioning-worker",
                        "provisioning-scheduler",
                        "server-verification-result-relay",
                        "backend-result-consumer",
                        "internal-execution-api",
                        "api",
                    ):
                        service_logs = subprocess.run(
                            compose + ["logs", "--no-color", service],
                            cwd=path,
                            env=env,
                            text=True,
                            capture_output=True,
                            check=False,
                        )
                        detail += "\n" + service_logs.stdout[-3000:]
                        for container in daemon.containers.list(
                            all=True,
                            filters={
                                "label": [
                                    "com.docker.compose.project=" + project,
                                    "com.docker.compose.service=" + service,
                                ]
                            },
                        ):
                            detail += "\n" + f"{container.name}: {container.status}"
                            detail += "\n" + json.dumps(container.attrs["State"])
                            detail += "\n" + container.logs(tail=80).decode(errors="replace")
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
                    "ALTER ROLE worker_runtime NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS;\n"
                    "ALTER ROLE worker_migrator NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS;\n"
                    "CREATE DATABASE worker OWNER worker_migrator;\n"
                    "GRANT CONNECT ON DATABASE worker TO worker_runtime;\n"
                    "REVOKE CONNECT ON DATABASE platform FROM PUBLIC;\n"
                    "GRANT CONNECT ON DATABASE platform TO platform;\n"
                    "REVOKE CONNECT ON DATABASE platform FROM worker_runtime, worker_migrator;\n"
                    "\\connect worker\n"
                    "GRANT USAGE ON SCHEMA public TO worker_runtime;\n"
                    "REVOKE CREATE ON SCHEMA public FROM PUBLIC, worker_runtime;\n"
                    "ALTER DEFAULT PRIVILEGES FOR ROLE worker_migrator IN SCHEMA public "
                    "GRANT ALL ON TABLES TO worker_runtime;\n"
                    "ALTER DEFAULT PRIVILEGES FOR ROLE worker_migrator IN SCHEMA public "
                    "GRANT ALL ON SEQUENCES TO worker_runtime;\n"
                    "DO $$ BEGIN\n"
                    "  IF has_database_privilege('worker_runtime', 'platform', 'CONNECT') "
                    "THEN RAISE EXCEPTION "
                    "'Worker runtime can connect to Backend database'; END IF;\n"
                    "  IF has_database_privilege('worker_migrator', 'platform', 'CONNECT') "
                    "THEN RAISE EXCEPTION "
                    "'Worker migrator can connect to Backend database'; END IF;\n"
                    "  IF has_schema_privilege('worker_runtime', 'public', 'CREATE') "
                    "THEN RAISE EXCEPTION 'Worker runtime can create database objects'; END IF;\n"
                    "  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'worker_runtime' "
                    "AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication "
                    "OR rolbypassrls)) "
                    "THEN RAISE EXCEPTION 'Worker runtime role has elevated privileges'; END IF;\n"
                    "END $$;\n"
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
                    "command-relay",
                    "provisioning-worker",
                    "provisioning-scheduler",
                    "server-verification-result-relay",
                    "backend-result-consumer",
                    "internal-execution-api",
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
                    "from importlib.resources import files; root = files('worker'); assert all("
                    "root.joinpath(path).is_file() for path in ("
                    "'templates/terraform/aws-customer-vps/1.0.0/main.tf', "
                    "'templates/ansible/customer-vps/1.0.0/configure_docker.yml'))",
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
                    "import importlib.util, shutil; "
                    "assert importlib.util.find_spec('worker') is None; "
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
                    "The API image contains Worker implementation or customer tooling"
                )
            api = run(compose + ["ps", "-q", "api"])
            seed_fixture = r"""
import asyncio, json, os
from uuid import uuid4
from api.composition import make_api_container
from hub.infra.persistence.organizations.models import (
    OrganizationMembershipRow,
    OrganizationRow,
)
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
        print(
            json.dumps(
                {
                    "organization_id": str(organization_id),
                    "user_id": str(user_id),
                }
            )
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
            organization_id = identifiers["organization_id"]
            with httpx.Client(
                base_url=f"http://127.0.0.1:{api_port}", timeout=10, trust_env=False
            ) as client:
                assert client.get("/health/ready").status_code == 200
                headers = {"Origin": f"http://127.0.0.1:{api_port}"}
                login = client.post(
                    "/api/v1/auth/login",
                    json={"username": "demo", "password": login_password},
                    headers=headers,
                )
                assert login.status_code == 200, (
                    "Packaged browser login failed: "
                    + str(login.status_code)
                    + " "
                    + login.text[:500]
                )
                headers["X-CSRF-Token"] = login.json()["csrf_token"]
                registered_server = client.post(
                    f"/api/v1/organizations/{organization_id}/servers",
                    json={
                        "name": "verification-acceptance",
                        "hostname": "8.8.8.8",
                        "port": 22,
                        "username": "acceptance",
                        "host_key_fingerprint": test_host_fingerprint,
                        "private_key": (
                            "-----BEGIN OPENSSH PRIVATE KEY-----\n"
                            "packaged-acceptance\n"
                            "-----END OPENSSH PRIVATE KEY-----"
                        ),
                    },
                    headers=headers,
                )
                assert registered_server.status_code == 201, (
                    "Packaged verification server registration failed: "
                    + str(registered_server.status_code)
                    + " "
                    + registered_server.text[:500]
                )
                server_id = registered_server.json()["server_id"]
                verification = client.post(
                    f"/api/v1/organizations/{organization_id}/servers/{server_id}/verification",
                    headers=headers,
                )
                if verification.status_code != 202:
                    api_logs = run(compose + ["logs", "--tail", "40", "api"], check=False)
                    for private_value in [*values.values(), login_password, test_host_key]:
                        api_logs = api_logs.replace(private_value, "[REDACTED]")
                    print("Packaged verification API logs:\n" + api_logs)
                assert verification.status_code == 202, (
                    "Packaged verification request failed: "
                    + str(verification.status_code)
                    + " "
                    + verification.text[:500]
                )
                verification_result = None
                for _ in range(90):
                    verification_response = client.get(
                        f"/api/v1/organizations/{organization_id}/servers/{server_id}/verification",
                        headers=headers,
                    )
                    if verification_response.status_code != 200:
                        time.sleep(1)
                        continue
                    verification_result = verification_response.json()
                    if verification_result.get("status") in {"succeeded", "failed"}:
                        break
                    time.sleep(1)
                assert verification_result is not None, (
                    "Packaged verification result was not readable"
                )
                if verification_result.get("status") != "succeeded":
                    for service in (
                        "command-relay",
                        "provisioning-worker",
                        "server-verification-result-relay",
                        "backend-result-consumer",
                    ):
                        service_logs = run(compose + ["logs", "--tail", "60", service], check=False)
                        for private_value in [*values.values(), login_password, test_host_key]:
                            service_logs = service_logs.replace(private_value, "[REDACTED]")
                        print(f"Packaged {service} logs:\n{service_logs}")
                assert verification_result.get("status") == "succeeded", (
                    "Packaged command-to-result verification did not succeed: "
                    + json.dumps(verification_result)
                )
                verified_server = client.get(
                    f"/api/v1/organizations/{organization_id}/servers/{server_id}",
                    headers=headers,
                )
                assert verified_server.status_code == 200
                assert verified_server.json()["inspection"]["distribution"] == "debian"
            print(
                "PACKAGED ACCEPTANCE PASSED: both databases, Worker migration, "
                "private context API, both relays, fake SSH verification, "
                "and Backend result application."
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
