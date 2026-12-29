"""Taskiq process composition stays independent from the HTTP application."""

import asyncio
import os
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from dishka import Scope
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq_redis import ListRedisScheduleSource, RedisStreamBroker

from hub.domain.delivery.application_deployment import ApplicationDeploymentExecutionStrategy
from hub.domain.delivery.image_build import ImageBuildExecutionStrategy
from hub.infra.persistence.outbox import SQLAlchemyTransactionalOutbox
from hub.messages.delivery import (
    APPLICATION_DEPLOY_TOPIC,
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    IMAGE_BUILD_TOPIC,
    IMAGE_BUILD_WORKFLOW_TOPIC,
    PREVIEW_CLEANUP_TOPIC,
    application_deploy,
    image_build,
    workflow_application_deploy,
    workflow_image_build,
)
from hub.messages.infrastructure import (
    RESOURCE_OPERATION_TOPIC,
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_TOPIC,
    TERRAFORM_PLAN_TOPIC,
    plan_customer_terraform,
)
from shared.db.settings import DatabaseSettings
from worker.brokers import application_broker as broker
from worker.brokers import infrastructure_broker
from worker.composition import (
    WorkerBackendSettings,
    close_worker,
    make_worker_container,
    start_worker,
)
from worker.jobs.builds.build_image import BuildImageJob
from worker.jobs.builds.contracts import (
    ImageBuildExecutionQueue,
    ImageBuildSourceProvider,
)
from worker.jobs.builds.customer_workflow import CustomerWorkflowImageBuildJob
from worker.jobs.deployments.contracts import ApplicationDeploymentExecutionQueue
from worker.jobs.deployments.deploy import DeployApplicationJob
from worker.jobs.deployments.maintenance import (
    CleanupPullRequestPreviewsJob,
    ExpireEnvironmentInstancesJob,
    PreviewCleanupExecution,
    SweepClosedPullRequestPreviewsJob,
)
from worker.jobs.deployments.preview import RecoverPreviewApplicationDeploymentsJob
from worker.jobs.resources.contracts import ProvisioningQueue
from worker.jobs.resources.expiration import ExpireResourceLeasesJob
from worker.jobs.resources.provision import ProvisionResourceJob
from worker.jobs.resources.reconciliation import ReconcileResourceProvidersJob
from worker.jobs.resources.recovery import RecoverResourceOperationsJob
from worker.relay import TaskiqOutboxPublisher, find_execution_task
from worker.scheduler import scheduler
from worker.settings import TaskiqSettings, WorkerRole
from worker.tasks import builds as _build_tasks
from worker.tasks import deployments as _deployment_tasks
from worker.tasks import infrastructure as _infrastructure_tasks
from worker.tasks import resources as _resource_tasks
from worker.tasks import source_control as _source_control_tasks
from worker.tasks.builds import BUILD_RECOVERY_TASK
from worker.tasks.deployments import DEPLOYMENT_RECOVERY_TASK, PREVIEW_DEPLOYMENT_RECOVERY_TASK
from worker.tasks.environments import (
    CLOSED_PULL_REQUEST_PREVIEW_SWEEP_TASK,
    ENVIRONMENT_INSTANCE_EXPIRY_TASK,
)
from worker.tasks.infrastructure import (
    SERVER_CONFIGURATION_RECOVERY_TASK,
    SERVER_VERIFICATION_RECOVERY_TASK,
    TERRAFORM_RUN_RECOVERY_TASK,
)
from worker.tasks.resources import (
    EXPIRED_RESOURCE_SWEEP_TASK,
    RESOURCE_OPERATION_RECOVERY_TASK,
    RESOURCE_PROVIDER_RECONCILIATION_TASK,
    process_resource_operation,
)
from worker.tasks.source_control import SOURCE_PREPARATION_RECOVERY_TASK

BACKEND = Path(__file__).parents[2]
SRC = BACKEND / "src"
DATABASE_URL = "postgresql+psycopg://runtime:runtime@127.0.0.1:5432/runtime_test"


def _isolated_environment() -> dict[str, str]:
    environment = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "SYSTEMROOT")
        if key in os.environ
    }
    environment["DATABASE_URL"] = DATABASE_URL
    environment.update(
        {
            "BACKEND_ENVIRONMENT": "test",
            "BACKEND_RESOURCE_KEY_ID": "test",
            "BACKEND_DOCKER_URL": "unix:///var/run/docker.sock",
            "BACKEND_POSTGRES_IMAGE": "postgres:16",
            "BACKEND_POSTGRES_VERSION": "16",
            "BACKEND_ADVERTISED_HOST": "127.0.0.1",
            "BACKEND_LOCAL_PROVIDER_ENABLED": "false",
            "BACKEND_LOCAL_TARGET_MAX_RESOURCES": "10",
            "BACKEND_LOCAL_TARGET_MAX_CPU_MILLIS": "10000",
            "BACKEND_LOCAL_TARGET_MAX_MEMORY_BYTES": "10737418240",
            "BACKEND_LOCAL_TARGET_MAX_STORAGE_BYTES": "107374182400",
            "BACKEND_OPA_URL": "http://opa:8181",
            "BACKEND_GITHUB_API_URL": "https://api.github.com",
            "DATABASE_CONNECT_TIMEOUT": "3",
            "DATABASE_POOL_SIZE": "5",
            "DATABASE_MAX_OVERFLOW": "5",
            "DATABASE_POOL_TIMEOUT": "30",
            "DATABASE_POOL_RECYCLE_SECONDS": "1800",
            "API_TITLE": "Ownlayer API",
            "API_VERSION": "0.1.0",
            "API_DESCRIPTION": (
                "Developer platform API for identity, projects, approved resources, "
                "connected GitHub repositories, external delivery status, and durable resources."
            ),
            "API_OPENAPI_URL": "/openapi.json",
            "API_DOCS_URL": "/docs",
            "API_REDOC_URL": "/redoc",
            "API_ALLOWED_ORIGINS": '["http://localhost:3000","http://127.0.0.1:3000"]',
            "API_TRUSTED_HOSTS": "[]",
            "API_COOKIE_SECURE": "true",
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
    )
    environment["TASKIQ_REDIS_URL"] = "redis://127.0.0.1:6379/15"
    # Deliberately omit BACKEND_TOKEN_PEPPER: the worker does not need API credentials.
    environment.pop("BACKEND_TOKEN_PEPPER", None)
    return environment


def _run_isolated_script(
    script: str, *arguments: str, worker_role: WorkerRole = WorkerRole.APPLICATION
) -> None:
    environment = _isolated_environment()
    environment["WORKER_ROLE"] = worker_role.value
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(SRC), *arguments],
        cwd=BACKEND,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("entrypoint", "worker_role"),
    (
        ("worker.runtime", WorkerRole.APPLICATION),
        ("worker.runtime", WorkerRole.PROVISIONING),
        ("worker.scheduler", WorkerRole.APPLICATION),
        ("worker.scheduler", WorkerRole.PROVISIONING),
    ),
)
def test_taskiq_entrypoints_do_not_import_api_or_fastapi_composition(
    entrypoint: str, worker_role: WorkerRole
) -> None:
    script = """
import importlib,sys
sys.path.insert(0,sys.argv[1])
importlib.import_module(sys.argv[2])
forbidden = [
    name for name in sys.modules
    if name == 'api' or name.startswith('api.')
    or name == 'dishka.integrations.fastapi'
    or name.startswith('dishka.integrations.fastapi.')
    or name
    in {'api.composition', 'backend', 'backend_composition', 'hub.module', 'identity.module'}
]
assert not forbidden, f'API composition modules loaded in worker: {forbidden}'
"""
    _run_isolated_script(script, entrypoint, worker_role=worker_role)


@pytest.mark.parametrize(
    ("worker_role", "forbidden_task_modules"),
    (
        (WorkerRole.APPLICATION, ("worker.tasks.infrastructure",)),
        (
            WorkerRole.PROVISIONING,
            (
                "worker.tasks.builds",
                "worker.tasks.deployments",
                "worker.tasks.environments",
                "worker.tasks.hosting",
                "worker.tasks.resources",
                "worker.tasks.source_control",
            ),
        ),
    ),
)
def test_role_task_loading_does_not_import_the_other_execution_pool(
    worker_role: WorkerRole, forbidden_task_modules: tuple[str, ...]
) -> None:
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from worker.settings import WorkerRole
from worker.tasks import load_task_modules
load_task_modules(WorkerRole(sys.argv[2]))
forbidden = [name for name in sys.argv[3].split(',') if name in sys.modules]
assert not forbidden, f'Other worker pool task modules loaded: {forbidden}'
"""
    _run_isolated_script(
        script,
        worker_role.value,
        ",".join(forbidden_task_modules),
        worker_role=worker_role,
    )


def test_api_app_lifecycle_does_not_load_taskiq_or_redis() -> None:
    script = """
import sys
sys.path.insert(0,sys.argv[1])
from fastapi.testclient import TestClient
from api.app import create_app
from api.settings.config import APISettings
from backend_settings import BackendSettings
from shared.db.settings import DatabaseSettings
app = create_app(
    BackendSettings(token_pepper='isolated-runtime-test-pepper-' * 2),
    database_settings=DatabaseSettings(database_url=sys.argv[2]),
    api_settings=APISettings(),
)
with TestClient(app):
    pass
forbidden = [
    name for name in sys.modules
    if name == 'taskiq' or name.startswith('taskiq.')
    or name == 'taskiq_redis' or name.startswith('taskiq_redis.')
    or name == 'worker.relay'
    or name.startswith('worker.relay.')
    or name == 'dishka.integrations.taskiq'
]
assert not forbidden, f'Taskiq modules loaded in API process: {forbidden}'
"""
    _run_isolated_script(script, DATABASE_URL)


def test_worker_composition_starts_closes_and_can_restart_without_external_connections() -> None:
    async def cycle() -> None:
        container = make_worker_container(
            WorkerBackendSettings(),
            database_settings=DatabaseSettings(database_url=DATABASE_URL),
            taskiq_settings=TaskiqSettings(
                redis_url="redis://127.0.0.1:6379/0",
                queue_name="test",
                consumer_group="test",
                max_connections=4,
                stream_max_length=1_000,
                idle_timeout_ms=1_000,
                reclaim_lock_timeout_seconds=10,
                outbox_batch_size=10,
                outbox_lease_seconds=30,
                outbox_retry_delay_seconds=1,
                recovery_rearm_seconds=30,
                retry_count=1,
                retry_delay_seconds=1,
                retry_max_delay_seconds=10,
            ),
        )
        await start_worker(container)
        assert isinstance(await container.get(AsyncEngine), AsyncEngine)
        assert isinstance(await container.get(ImageBuildExecutionQueue), ImageBuildExecutionQueue)
        assert isinstance(
            await container.get(ApplicationDeploymentExecutionQueue),
            ApplicationDeploymentExecutionQueue,
        )
        assert isinstance(await container.get(ImageBuildSourceProvider), ImageBuildSourceProvider)
        async with container(scope=Scope.REQUEST) as request_container:
            assert isinstance(await request_container.get(TaskiqSettings), TaskiqSettings)
            assert isinstance(
                await request_container.get(RecoverResourceOperationsJob),
                RecoverResourceOperationsJob,
            )
            assert isinstance(await request_container.get(BuildImageJob), BuildImageJob)
            assert isinstance(
                await request_container.get(CustomerWorkflowImageBuildJob),
                CustomerWorkflowImageBuildJob,
            )
            assert isinstance(
                await request_container.get(DeployApplicationJob), DeployApplicationJob
            )
            assert isinstance(
                await request_container.get(PreviewCleanupExecution), PreviewCleanupExecution
            )
            assert isinstance(
                await request_container.get(ExpireEnvironmentInstancesJob),
                ExpireEnvironmentInstancesJob,
            )
            assert isinstance(
                await request_container.get(CleanupPullRequestPreviewsJob),
                CleanupPullRequestPreviewsJob,
            )
            assert isinstance(
                await request_container.get(SweepClosedPullRequestPreviewsJob),
                SweepClosedPullRequestPreviewsJob,
            )
            assert isinstance(
                await request_container.get(RecoverPreviewApplicationDeploymentsJob),
                RecoverPreviewApplicationDeploymentsJob,
            )
            assert await request_container.get(ProvisionResourceJob | None) is None
            assert await request_container.get(ReconcileResourceProvidersJob | None) is None
            assert await request_container.get(ExpireResourceLeasesJob | None) is None
        assert await container.get(ProvisioningQueue | None) is None
        await close_worker(container)

    asyncio.run(cycle())
    # A fresh worker process gets a fresh container and engine after restart.
    asyncio.run(cycle())


def test_infrastructure_worker_starts_without_general_worker_or_customer_credentials() -> None:
    from worker.composition import close_worker, start_worker
    from worker.jobs.servers.configure import (
        ConfigureServerJob,
    )
    from worker.jobs.servers.verify import (
        VerifyServerJob,
    )

    async def cycle() -> None:
        container = make_worker_container(role=WorkerRole.PROVISIONING)
        await start_worker(container)
        async with container() as request_container:
            assert await request_container.get(VerifyServerJob | None) is None
            assert await request_container.get(ConfigureServerJob | None) is None
        await close_worker(container)

    asyncio.run(cycle())


def test_enabled_customer_server_execution_has_worker_handlers(monkeypatch) -> None:
    from cryptography.fernet import Fernet

    from worker.composition import close_worker, start_worker, validate_worker_startup
    from worker.jobs.servers.configure import (
        ConfigureServerJob,
    )
    from worker.jobs.servers.verify import (
        VerifyServerJob,
    )

    monkeypatch.setenv("BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID", "test-server-v1")

    async def cycle() -> None:
        container = make_worker_container(role=WorkerRole.PROVISIONING)
        await start_worker(container)
        async with container() as request_container:
            assert isinstance(
                await request_container.get(VerifyServerJob | None),
                VerifyServerJob,
            )
            assert isinstance(
                await request_container.get(ConfigureServerJob | None),
                ConfigureServerJob,
            )
        await validate_worker_startup(container)
        await close_worker(container)

    asyncio.run(cycle())


def test_role_selected_taskiq_entrypoints_are_in_the_runtime_wheel() -> None:
    pyproject = tomllib.loads((BACKEND / "pyproject.toml").read_text())
    included = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["only-include"]
    assert "src/worker" in included


def test_outbox_publisher_dispatches_through_taskiq_kicker_with_stable_id() -> None:
    message_id = uuid4()
    calls: list[tuple[str, dict[str, str]]] = []

    class FakeKicker:
        task_id: str | None = None

        def with_task_id(self, task_id: str) -> "FakeKicker":
            self.task_id = task_id
            return self

        async def kiq(self, **payload: str) -> None:
            assert self.task_id is not None
            calls.append((self.task_id, payload))

    class FakeTask:
        def kicker(self) -> FakeKicker:
            return FakeKicker()

    async def publish() -> None:
        publisher = TaskiqOutboxPublisher(
            lambda topic: FakeTask() if topic == "resource.process" else None
        )
        await publisher.publish("resource.process", {"operation_id": "operation-1"}, message_id)

    asyncio.run(publish())

    assert calls == [(str(message_id), {"operation_id": "operation-1"})]


@pytest.mark.parametrize(
    ("strategy", "expected_topic"),
    [
        (ImageBuildExecutionStrategy.HUB_MANAGED, IMAGE_BUILD_TOPIC),
        (ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS, IMAGE_BUILD_WORKFLOW_TOPIC),
    ],
)
def test_build_outbox_routes_by_accepted_execution_strategy(strategy, expected_topic):
    class Session:
        statement = None

        async def execute(self, statement):
            self.statement = statement

    session = Session()
    build_id = uuid4()
    message = (
        workflow_image_build(build_id, 1)
        if strategy is ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
        else image_build(build_id, 1)
    )

    asyncio.run(
        SQLAlchemyTransactionalOutbox(session).schedule(message, available_at=datetime.now(UTC))
    )

    assert session.statement is not None
    parameters = session.statement.compile(dialect=postgresql.dialect()).params
    assert parameters["topic"] == expected_topic


@pytest.mark.parametrize(
    ("strategy", "expected_topic"),
    [
        (ApplicationDeploymentExecutionStrategy.HUB_MANAGED, APPLICATION_DEPLOY_TOPIC),
        (
            ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS,
            APPLICATION_DEPLOY_WORKFLOW_TOPIC,
        ),
    ],
)
def test_deployment_outbox_routes_by_accepted_execution_strategy(strategy, expected_topic):
    class Session:
        statement = None

        async def execute(self, statement):
            self.statement = statement

    session = Session()
    deployment_id = uuid4()
    message = (
        workflow_application_deploy(deployment_id, 1)
        if strategy is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
        else application_deploy(deployment_id, 1)
    )

    asyncio.run(
        SQLAlchemyTransactionalOutbox(session).schedule(message, available_at=datetime.now(UTC))
    )

    assert session.statement is not None
    parameters = session.statement.compile(dialect=postgresql.dialect()).params
    assert parameters["topic"] == expected_topic


def test_terraform_outbox_recovery_uses_a_new_dispatch_generation() -> None:
    run_id = uuid4()

    class Session:
        statement = None

        async def execute(self, statement):
            self.statement = statement

    async def enqueue(generation: int) -> dict[str, object]:
        session = Session()
        await SQLAlchemyTransactionalOutbox(session).schedule(
            plan_customer_terraform(run_id, generation), available_at=datetime.now(UTC)
        )
        assert session.statement is not None
        return session.statement.compile(dialect=postgresql.dialect()).params

    first = asyncio.run(enqueue(0))
    recovered = asyncio.run(enqueue(1))

    assert first["topic"] == recovered["topic"]
    assert first["payload"] == recovered["payload"]
    assert first["id"] != recovered["id"]


def test_shared_stream_broker_and_scheduler_register_subdomain_tasks() -> None:
    from worker.tasks import load_task_modules

    load_task_modules()
    _ = _build_tasks, _deployment_tasks, _infrastructure_tasks
    _ = _resource_tasks
    _ = _source_control_tasks
    assert isinstance(broker, RedisStreamBroker)
    assert isinstance(scheduler.sources[0], ListRedisScheduleSource)
    assert broker.find_task(RESOURCE_OPERATION_TOPIC) is not None
    assert broker.find_task(RESOURCE_OPERATION_RECOVERY_TASK) is not None
    assert broker.find_task(RESOURCE_PROVIDER_RECONCILIATION_TASK) is not None
    assert broker.find_task(EXPIRED_RESOURCE_SWEEP_TASK) is not None
    assert infrastructure_broker.find_task(SERVER_CONFIGURE_TOPIC) is not None
    assert infrastructure_broker.find_task(SERVER_CONFIGURATION_RECOVERY_TASK) is not None
    assert infrastructure_broker.find_task(SERVER_VERIFICATION_RECOVERY_TASK) is not None
    assert infrastructure_broker.find_task(TERRAFORM_PLAN_TOPIC) is not None
    assert infrastructure_broker.find_task(TERRAFORM_RUN_RECOVERY_TASK) is not None
    assert broker.find_task(IMAGE_BUILD_TOPIC) is not None
    assert broker.find_task(BUILD_RECOVERY_TASK) is not None
    assert broker.find_task(IMAGE_BUILD_WORKFLOW_TOPIC) is not None
    assert broker.find_task("image.build.cancel.v1") is not None
    assert broker.find_task(APPLICATION_DEPLOY_TOPIC) is not None
    assert broker.find_task(DEPLOYMENT_RECOVERY_TASK) is not None
    assert broker.find_task("preview.deploy.v1") is not None
    assert broker.find_task(PREVIEW_DEPLOYMENT_RECOVERY_TASK) is not None
    assert broker.find_task(ENVIRONMENT_INSTANCE_EXPIRY_TASK) is not None
    assert broker.find_task(CLOSED_PULL_REQUEST_PREVIEW_SWEEP_TASK) is not None
    assert broker.find_task(PREVIEW_CLEANUP_TOPIC) is not None
    assert broker.find_task(SOURCE_PREPARATION_RECOVERY_TASK) is not None


def test_customer_vps_verification_uses_its_own_stream_and_registered_task() -> None:
    _ = _infrastructure_tasks
    assert infrastructure_broker.queue_name != broker.queue_name
    assert infrastructure_broker.consumer_group_name != broker.consumer_group_name
    assert infrastructure_broker.find_task(SERVER_VERIFY_TOPIC) is not None


def test_execution_task_routing_uses_exact_local_broker_ownership() -> None:
    from worker.tasks import load_task_modules

    load_task_modules()

    assert find_execution_task(IMAGE_BUILD_TOPIC) is broker.local_task_registry[IMAGE_BUILD_TOPIC]
    assert (
        find_execution_task(SERVER_VERIFY_TOPIC)
        is infrastructure_broker.local_task_registry[SERVER_VERIFY_TOPIC]
    )
    assert find_execution_task("unregistered.execution.v1") is None

    infrastructure_broker.local_task_registry[IMAGE_BUILD_TOPIC] = broker.local_task_registry[
        IMAGE_BUILD_TOPIC
    ]
    try:
        with pytest.raises(ValueError, match="Ambiguous"):
            find_execution_task(IMAGE_BUILD_TOPIC)
    finally:
        infrastructure_broker.local_task_registry.pop(IMAGE_BUILD_TOPIC)


@pytest.mark.parametrize("worker_role", (WorkerRole.APPLICATION, WorkerRole.PROVISIONING))
def test_legacy_task_alias_registrations_preserve_execution_labels_and_pool_isolation(
    worker_role: WorkerRole,
) -> None:
    script = """
import importlib, sys
sys.path.insert(0, sys.argv[1])
from worker.settings import WorkerRole
from worker.brokers import application_broker, infrastructure_broker
from worker.tasks.compatibility import (
    LEGACY_EXECUTION_TOPICS, LEGACY_SCHEDULED_TASKS, register_legacy_task_aliases,
)
role = WorkerRole(sys.argv[2])
module_names = (
    ('worker.tasks.builds', 'worker.tasks.deployments', 'worker.tasks.environments',
     'worker.tasks.resources', 'worker.tasks.source_control', 'worker.tasks.hosting')
    if role is WorkerRole.APPLICATION else ('worker.tasks.infrastructure',)
)
for module_name in module_names:
    importlib.import_module(module_name)
owner = application_broker if role is WorkerRole.APPLICATION else infrastructure_broker
other = infrastructure_broker if role is WorkerRole.APPLICATION else application_broker
canonical_before = dict(owner.local_task_registry)
labels_before = {name: dict(task.labels) for name, task in canonical_before.items()}
aliases = {**LEGACY_EXECUTION_TOPICS, **LEGACY_SCHEDULED_TASKS}
register_legacy_task_aliases(role)
assert all(owner.local_task_registry[name] is task for name, task in canonical_before.items())
expected_alias_names = set()
for legacy_name, canonical_name in aliases.items():
    canonical = canonical_before.get(canonical_name)
    alias = owner.local_task_registry.get(legacy_name)
    if canonical is None:
        assert alias is None
        continue
    expected_alias_names.add(legacy_name)
    assert alias is not None
    assert alias.original_func is canonical.original_func
    expected_labels = {
        key: value for key, value in labels_before[canonical_name].items()
        if key != 'schedule'
    }
    assert alias.labels == expected_labels
    assert 'schedule' not in alias.labels
    assert canonical.labels == labels_before[canonical_name]
assert set(owner.local_task_registry) == set(canonical_before) | expected_alias_names
assert not other.local_task_registry
"""
    _run_isolated_script(script, worker_role.value, worker_role=worker_role)


def test_resource_operation_task_retries_when_required_worker_is_unavailable() -> None:
    class Container:
        def __call__(self, scope):
            assert scope is Scope.REQUEST
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, error_type, error, traceback):
            return None

        async def get(self, dependency, component=None):
            assert dependency == ProvisionResourceJob | None
            return None

    async def run() -> None:
        try:
            await process_resource_operation.original_func(uuid4(), dishka_container=Container())
        except RuntimeError as error:
            assert str(error) == "Resource operation processing is not configured"
        else:
            raise AssertionError("Missing resource workers must not acknowledge execution")

    asyncio.run(run())
