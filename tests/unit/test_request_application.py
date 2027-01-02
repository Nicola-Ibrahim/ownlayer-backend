"""Pure application tests for registration, request acceptance, and scoped reads."""

import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import ValidationError

from hub.application.interfaces.resources import ResourceRequestReplay
from hub.application.projects.create_environment import (
    CreateProjectEnvironmentCommand,
    CreateProjectEnvironmentHandler,
)
from hub.application.projects.get_project import (
    GetProjectHandler,
    GetProjectQuery,
    GetProjectResult,
    ProjectEnvironmentResult,
)
from hub.application.projects.update_environment_policy import (
    UpdateEnvironmentPolicyCommand,
    UpdateEnvironmentPolicyHandler,
)
from hub.application.projects.update_project import UpdateProjectCommand, UpdateProjectHandler
from hub.application.resources.catalog import (
    ApprovedResourceCatalog,
    PostgresOption,
    ResourceSize,
    VirtualMachineOption,
)
from hub.application.resources.get_resource import (
    GetResourceHandler,
    GetResourceQuery,
    GetResourceResult,
)
from hub.application.resources.get_resource_operation import (
    GetResourceOperationHandler,
    GetResourceOperationQuery,
    GetResourceOperationResult,
)
from hub.application.resources.list_catalog import ListCatalogHandler, ListCatalogQuery
from hub.application.resources.list_resources import (
    ListResourcesHandler,
    ListResourcesQuery,
    ListResourcesResult,
)
from hub.application.resources.request_resource_provisioning import (  # noqa: E501  # noqa: E501
    AcceptedResourceRequest,
    RequestResourceProvisioningCommand,
    RequestResourceProvisioningHandler,
    ResourceRequestInput,
    ResourceRequestOperation,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.projects.environment import Environment, EnvironmentLifetime, EnvironmentName
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import Capacity, ResourceAdmission
from hub.domain.resources.idempotency import IdempotencyKey
from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.resource import Resource, ResourceName, ResourceRevision
from hub.domain.resources.specification import DatabaseSpecification, VirtualMachineSpecification
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal

PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
ORGANIZATION_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OTHER_PROJECT_ID = UUID("22222222-2222-4222-8222-222222222222")
USER_ID = UUID("33333333-3333-4333-8333-333333333333")
PRINCIPAL = AuthenticatedPrincipal(USER_ID, UUID("44444444-4444-4444-8444-444444444444"))
ENVIRONMENT_ID = UUID("55555555-5555-4555-8555-555555555555")
RESOURCE_ID = UUID("66666666-6666-4666-8666-666666666666")
OPERATION_ID = UUID("77777777-7777-4777-8777-777777777777")
INSTALLATION_ID = UUID("88888888-8888-4888-8888-888888888888")
NOW = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)


def available_local_target(
    provisioning_timeout: timedelta = timedelta(minutes=5),
) -> InfrastructureTarget:
    return InfrastructureTarget(
        id="local",
        name="Local Docker",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.POSTGRES_DATABASE}),
        available=True,
        configuration_reference="WORKER_DOCKER_URL",
        capacity=Capacity(10, 10000, 10737418240, 107374182400),
        provisioning_timeout=provisioning_timeout,
    )


class FakePlatformLedgerRepository:
    """Record application calls without a database or provisioning provider."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.replay: ResourceOperation | None = None
        self.replay_resource: Resource | None = None
        self.replay_after_admission = False
        self.replay_calls = 0
        self.replay_hash_mismatch = False
        self.replay_ttl_seconds: int | None = 1800
        self.replay_operation_missing = False
        self.environment_maximum_lifetime_seconds = 86_400
        self.active_resources_for_environment = False
        self.project: GetProjectResult | None = None
        self.domain_project: Project | None = None
        self.resource: GetResourceResult | None = None
        self.operation: GetResourceOperationResult | None = None

    async def get(self, project_id):
        self.calls.append(("get", project_id))
        return self.domain_project

    async def get_for_update(self, project_id):
        self.calls.append(("get_for_update", project_id))
        return self.domain_project

    async def add(self, project):
        self.calls.append(("add", project))
        self.domain_project = project

    async def save(self, project):
        self.calls.append(("save", project))
        self.domain_project = project
        return True

    async def initialize_project_quota(self, project_id, capacity):
        self.calls.append(("initialize_project_quota", project_id, capacity))

    async def has_active_resources_for_environment(self, *, project_id, environment_id):
        return self.active_resources_for_environment

    async def initialize_target_quota(self, target_id, capacity):
        self.calls.append(("initialize_target_quota", target_id, capacity))

    async def get_by_name(self, organization_id, project_name):
        self.calls.append(("get_by_name", organization_id, project_name))
        if self.domain_project is not None and self.domain_project.name.value == project_name:
            return self.domain_project
        return None

    async def current_time(self):
        return NOW

    async def get_project(self, project_id):
        self.calls.append(("get_project", project_id))
        if self.project is not None:
            return self.project
        if self.domain_project is None:
            return None
        return GetProjectResult(
            project_id=self.domain_project.id,
            organization_id=self.domain_project.organization_id,
            name=self.domain_project.name.value,
            environments=tuple(
                ProjectEnvironmentResult(
                    id=item.id,
                    name=item.name.value,
                    maximum_lifetime_seconds=item.maximum_lifetime_seconds,
                )
                for item in self.domain_project.environments
            ),
        )

    async def replay_request(self, *, project_id, actor_id, route, key):
        self.calls.append(("replay_request", project_id, actor_id, route, key))
        self.replay_calls += 1
        if self.replay_after_admission and self.replay_calls == 1:
            return None
        if self.replay is None:
            return None
        resource = self.replay_resource or _replay_resource(
            self.replay.resource_id,
            _command(display_name="other-db") if self.replay_hash_mismatch else _command(),
        )
        return ResourceRequestReplay(
            resource=resource,
            operation=None if self.replay_operation_missing else self.replay,
            requested_ttl_seconds=self.replay_ttl_seconds,
        )

    async def lock_admission(self, *, project_id, resource):
        self.calls.append(("lock_admission", project_id, resource))
        unlimited = Capacity(100, 100000, 100 * 1024**3, 100 * 1024**3)
        empty = Capacity(0, 0, 0, 0)
        return ResourceAdmission(
            project_id=project_id,
            environment_id=resource.environment_id,
            target_id=resource.specification.target_id,
            project_usage=empty,
            project_exists=True,
            environment_exists=True,
            environment_maximum_lifetime_seconds=self.environment_maximum_lifetime_seconds,
            project_limit=unlimited,
            target_usage=empty,
            target_limit=unlimited,
            accepted_at=NOW,
        )

    async def add_resource(self, resource):
        self.calls.append(("add_resource", resource))

    async def store_connection(self, secret):
        self.calls.append(("store_connection", secret))

    async def add_operation(self, operation, *, created_at):
        self.calls.append(("add_operation", operation, created_at))

    async def reserve_capacity(self, resource):
        self.calls.append(("reserve_capacity", resource))

    async def record_idempotent_request(
        self, *, actor_id, resource, operation_id, route, key, requested_ttl_seconds
    ):
        self.calls.append(
            (
                "record_idempotent_request",
                actor_id,
                resource,
                operation_id,
                route,
                key,
                requested_ttl_seconds,
            )
        )
        self.replay = next(call[1] for call in self.calls if call[0] == "add_operation")
        self.replay_resource = next(call[1] for call in self.calls if call[0] == "add_resource")
        self.replay_ttl_seconds = requested_ttl_seconds

    async def list_resources(self, project_id, after, limit, *, status=None):
        self.calls.append(("list_resources", project_id, after, limit, status))
        return ListResourcesResult(items=())

    async def find_resource(self, resource_id, *, project_id):
        self.calls.append(("find_resource", resource_id))
        return self.resource

    async def find_operation(self, operation_id, *, project_id):
        self.calls.append(("find_operation", operation_id))
        return self.operation


class FakeResourceOperationScheduler:
    def __init__(self, calls: list[tuple]) -> None:
        self.calls = calls

    async def schedule(self, message, *, available_at=None):
        self.calls.append(("schedule", UUID(message.payload["operation_id"]), available_at))


class FakeDatabaseCredentialGenerator:
    def generate(self):
        from shared.database_credentials import DatabaseCredentials

        return DatabaseCredentials("app", "demo", "password", "admin-password")


class FakeResourceCredentialCipher:
    key_id = "test-key"

    def encrypt(self, resource_id, credentials):
        return f"{resource_id}:{credentials.user}".encode()

    def decrypt(self, resource_id, ciphertext, key_id):
        raise AssertionError("This fixture only tests request acceptance")


def _request_handler(
    repository,
    catalog,
    *,
    environment_lifetime: EnvironmentLifetime = EnvironmentLifetime.EPHEMERAL,
):
    lifetime_seconds = 86_400 if environment_lifetime is EnvironmentLifetime.EPHEMERAL else None
    project = Project(
        PROJECT_ID,
        ORGANIZATION_ID,
        ProjectName("resource-project"),
        (
            Environment(
                ENVIRONMENT_ID,
                PROJECT_ID,
                EnvironmentName("development"),
                lifetime_seconds,
                environment_lifetime,
            ),
        ),
    )

    class ProjectLookup:
        async def get(self, project_id):
            return project if project_id == PROJECT_ID else None

    operation = ResourceRequestOperation(
        repository,
        ProjectLookup(),
        FakeResourceOperationScheduler(repository.calls),
        catalog,
        INSTALLATION_ID,
        FakeDatabaseCredentialGenerator(),
        FakeResourceCredentialCipher(),
    )
    return RequestResourceProvisioningHandler(operation, PRINCIPAL)


def _command(**overrides) -> ResourceRequestInput:
    values = {
        "environment_id": ENVIRONMENT_ID,
        "display_name": "feature-db",
        "template_id": "postgres",
        "version": "16",
        "target_id": "local",
        "size_id": "small",
        "ttl_seconds": 1800,
    }
    values.update(overrides)
    return ResourceRequestInput(**values)


def _replay_resource(resource_id, request: ResourceRequestInput) -> Resource:
    return Resource.request(
        resource_id=resource_id,
        project_id=PROJECT_ID,
        environment_id=request.environment_id,
        owner_id=USER_ID,
        installation_id=INSTALLATION_ID,
        name=ResourceName(request.display_name),
        specification=DatabaseSpecification(
            request.template_id,
            request.version,
            request.target_id,
            request.size_id,
            250,
            512 * 1024 * 1024,
            1024 * 1024 * 1024,
        ),
        now=NOW,
        ttl_seconds=request.ttl_seconds,
        max_lifetime_seconds=max(request.ttl_seconds, 3600),
    )


class RequestApplicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_customer_can_add_persistent_environment_to_unconfigured_project(self) -> None:
        repository = FakePlatformLedgerRepository()
        repository.domain_project = Project.create(
            project_id=PROJECT_ID,
            organization_id=ORGANIZATION_ID,
            name=ProjectName("demo"),
        )

        result = await CreateProjectEnvironmentHandler(repository).execute(
            CreateProjectEnvironmentCommand(
                project_id=PROJECT_ID,
                name="production",
                lifetime="persistent",
                maximum_lifetime_seconds=None,
            )
        )

        self.assertEqual(result.name, "production")
        self.assertEqual(result.lifetime, "persistent")
        self.assertIsNone(result.maximum_lifetime_seconds)
        self.assertEqual(len(repository.domain_project.environments), 1)
        self.assertEqual(repository.domain_project.environments[0].project_id, PROJECT_ID)
        self.assertEqual(repository.calls[0], ("get_for_update", PROJECT_ID))
        self.assertEqual(repository.calls[-1][0], "save")

    def test_project_rejects_duplicate_environments(self) -> None:
        with self.assertRaises(DomainError):
            Project(
                PROJECT_ID,
                ORGANIZATION_ID,
                ProjectName("demo"),
                (
                    Environment(ENVIRONMENT_ID, PROJECT_ID, EnvironmentName("dev")),
                    Environment(UUID(int=56), PROJECT_ID, EnvironmentName("dev")),
                ),
            )

    async def test_project_rename_preserves_environment_identity_and_configuration(self) -> None:
        repository = FakePlatformLedgerRepository()
        repository.domain_project = Project.register(
            project_id=PROJECT_ID,
            organization_id=ORGANIZATION_ID,
            name=ProjectName("old-name"),
            environment_names=(EnvironmentName("dev"), EnvironmentName("prod")),
            environment_ids=(UUID(int=81), UUID(int=82)),
        )

        updated = await UpdateProjectHandler(repository).execute(
            UpdateProjectCommand(project_id=PROJECT_ID, name="new-name")
        )

        self.assertEqual(updated.name, "new-name")
        self.assertEqual(
            updated.environments,
            (
                ProjectEnvironmentResult(
                    id=UUID(int=81), name="dev", maximum_lifetime_seconds=86_400
                ),
                ProjectEnvironmentResult(
                    id=UUID(int=82), name="prod", maximum_lifetime_seconds=86_400
                ),
            ),
        )

    async def test_environment_lifetime_policy_updates_project_aggregate_and_repository(self):
        repository = FakePlatformLedgerRepository()
        repository.domain_project = Project.register(
            project_id=PROJECT_ID,
            organization_id=ORGANIZATION_ID,
            name=ProjectName("demo"),
            environment_names=(EnvironmentName("preview"),),
            environment_ids=(ENVIRONMENT_ID,),
        )

        class NoEnvironmentInstances:
            async def has_instances_for_definition(self, *, project_id, definition_id):
                return False

        result = await UpdateEnvironmentPolicyHandler(
            repository, NoEnvironmentInstances(), repository
        ).execute(
            UpdateEnvironmentPolicyCommand(
                project_id=PROJECT_ID,
                environment_id=ENVIRONMENT_ID,
                maximum_lifetime_seconds=3600,
            )
        )

        self.assertEqual(result.maximum_lifetime_seconds, 3600)
        self.assertEqual(repository.domain_project.environments[0].maximum_lifetime_seconds, 3600)
        self.assertEqual(sum(call[0] == "save" for call in repository.calls), 1)

    async def test_persistent_environment_has_no_expiry_policy(self) -> None:
        repository = FakePlatformLedgerRepository()
        repository.domain_project = Project.register(
            project_id=PROJECT_ID,
            organization_id=ORGANIZATION_ID,
            name=ProjectName("demo"),
            environment_names=(EnvironmentName("production"),),
            environment_ids=(ENVIRONMENT_ID,),
        )

        class NoEnvironmentInstances:
            async def has_instances_for_definition(self, *, project_id, definition_id):
                return False

        result = await UpdateEnvironmentPolicyHandler(
            repository, NoEnvironmentInstances(), repository
        ).execute(
            UpdateEnvironmentPolicyCommand(
                project_id=PROJECT_ID,
                environment_id=ENVIRONMENT_ID,
                lifetime="persistent",
                maximum_lifetime_seconds=None,
            )
        )

        self.assertEqual(result.lifetime, "persistent")
        self.assertIsNone(result.maximum_lifetime_seconds)
        self.assertIsNone(repository.domain_project.environments[0].maximum_lifetime_seconds)

    async def test_environment_lifetime_cannot_change_after_instances_exist(self) -> None:
        repository = FakePlatformLedgerRepository()
        repository.domain_project = Project.register(
            project_id=PROJECT_ID,
            organization_id=ORGANIZATION_ID,
            name=ProjectName("demo"),
            environment_names=(EnvironmentName("preview"),),
            environment_ids=(ENVIRONMENT_ID,),
        )

        class ExistingEnvironmentInstances:
            async def has_instances_for_definition(self, *, project_id, definition_id):
                return True

        with self.assertRaises(HubApplicationError) as error:
            await UpdateEnvironmentPolicyHandler(
                repository, ExistingEnvironmentInstances(), repository
            ).execute(
                UpdateEnvironmentPolicyCommand(
                    project_id=PROJECT_ID,
                    environment_id=ENVIRONMENT_ID,
                    lifetime="persistent",
                )
            )

        self.assertEqual(error.exception.code, "environment_lifetime_in_use")
        self.assertFalse(any(call[0] == "save" for call in repository.calls))

    async def test_environment_lifetime_cannot_change_while_leased_resources_exist(self) -> None:
        repository = FakePlatformLedgerRepository()
        repository.domain_project = Project.register(
            project_id=PROJECT_ID,
            organization_id=ORGANIZATION_ID,
            name=ProjectName("demo"),
            environment_names=(EnvironmentName("development"),),
            environment_ids=(ENVIRONMENT_ID,),
        )
        repository.active_resources_for_environment = True

        class NoEnvironmentInstances:
            async def has_instances_for_definition(self, *, project_id, definition_id):
                return False

        with self.assertRaises(HubApplicationError) as error:
            await UpdateEnvironmentPolicyHandler(
                repository, NoEnvironmentInstances(), repository
            ).execute(
                UpdateEnvironmentPolicyCommand(
                    project_id=PROJECT_ID,
                    environment_id=ENVIRONMENT_ID,
                    lifetime="persistent",
                )
            )

        self.assertEqual(error.exception.code, "environment_lifetime_in_use")
        self.assertFalse(any(call[0] == "save" for call in repository.calls))

    async def test_project_update_does_not_upsert_when_aggregate_disappears(self) -> None:
        class MissingOnSave(FakePlatformLedgerRepository):
            async def save(self, project):
                self.calls.append(("save", project))
                return False

        repository = MissingOnSave()
        repository.domain_project = Project.register(
            project_id=PROJECT_ID,
            organization_id=ORGANIZATION_ID,
            name=ProjectName("old-name"),
            environment_names=(EnvironmentName("dev"),),
            environment_ids=(UUID(int=81),),
        )

        with self.assertRaises(HubApplicationError):
            await UpdateProjectHandler(repository).execute(
                UpdateProjectCommand(project_id=PROJECT_ID, name="new-name")
            )

    def test_domain_values_reject_invalid_key_and_resource_name(self) -> None:
        invalid = (
            ("bad key", _command()),
            ("valid-key", _command(display_name="  ")),
            ("valid-key", _command(display_name="x" * 101)),
        )
        for key, command in invalid:
            with self.subTest(key=key), self.assertRaises(DomainError):
                IdempotencyKey(key) if key == "bad key" else ResourceName(command.display_name)

    async def test_default_catalog_is_unavailable_and_never_accepts_request(self) -> None:
        repository = FakePlatformLedgerRepository()
        service = _request_handler(repository, ApprovedResourceCatalog())

        with self.assertRaises(HubApplicationError) as caught:
            await service.execute(
                RequestResourceProvisioningCommand(
                    project_id=PROJECT_ID,
                    request=_command(),
                    idempotency_key="request-key",
                )
            )

        self.assertEqual(caught.exception.kind, "unavailable")
        self.assertEqual([call[0] for call in repository.calls], ["replay_request"])

    async def test_persistent_environment_cannot_accept_a_leased_resource(self) -> None:
        option = PostgresOption(
            version="16",
            size=ResourceSize("small", 250, 512, 1024),
            max_lifetime_seconds=7200,
            requestable=True,
            unavailable_reason=None,
        )
        repository = FakePlatformLedgerRepository()
        service = _request_handler(
            repository,
            ApprovedResourceCatalog((option,), targets=(available_local_target(),)),
            environment_lifetime=EnvironmentLifetime.PERSISTENT,
        )

        with self.assertRaises(HubApplicationError) as caught:
            await service.execute(
                RequestResourceProvisioningCommand(
                    project_id=PROJECT_ID,
                    request=_command(),
                    idempotency_key="persistent-resource",
                )
            )

        self.assertEqual(caught.exception.code, "persistent_resource_lease_unsupported")
        self.assertNotIn("add_resource", [call[0] for call in repository.calls])
        self.assertNotIn("initialize_target_quota", [call[0] for call in repository.calls])

    async def test_supported_option_uses_catalog_limits_and_acceptance_expiry(self) -> None:
        option = PostgresOption(
            version="16",
            size=ResourceSize("small", 250, 512, 1024),
            max_lifetime_seconds=7200,
            requestable=True,
            unavailable_reason=None,
        )
        repository = FakePlatformLedgerRepository()
        service = _request_handler(
            repository, ApprovedResourceCatalog((option,), targets=(available_local_target(),))
        )

        result = await service.execute(
            RequestResourceProvisioningCommand(
                project_id=PROJECT_ID,
                request=_command(ttl_seconds=3600),
                idempotency_key="key-1",
            )
        )

        resource = next(call[1] for call in repository.calls if call[0] == "add_resource")
        operation = next(call[1] for call in repository.calls if call[0] == "add_operation")
        self.assertEqual(result.resource_id, resource.id)
        self.assertEqual(result.operation_id, operation.id)
        self.assertEqual(result.status, operation.status)
        self.assertEqual(resource.lease.max_lifetime_seconds, 7200)
        self.assertEqual(resource.specification.cpu_millis, 250)
        self.assertEqual(resource.lease.expires_at, NOW + timedelta(seconds=3600))
        self.assertEqual(resource.installation_id, INSTALLATION_ID)
        self.assertEqual(operation.action, "provision")
        self.assertEqual(operation.resource_id, resource.id)
        self.assertEqual(
            [call[0] for call in repository.calls[-6:]],
            [
                "add_resource",
                "store_connection",
                "add_operation",
                "reserve_capacity",
                "record_idempotent_request",
                "schedule",
            ],
        )
        target_initialization = next(
            call for call in repository.calls if call[0] == "initialize_target_quota"
        )
        self.assertEqual(target_initialization[1], "local")
        self.assertEqual(target_initialization[2], available_local_target().capacity)

    async def test_resource_operation_uses_target_provisioning_deadline(self) -> None:
        timeout = timedelta(hours=2)
        repository = FakePlatformLedgerRepository()
        target = available_local_target(provisioning_timeout=timeout)
        option = PostgresOption(
            version="16",
            size=ResourceSize("small", 250, 512, 1024),
            requestable=True,
            unavailable_reason=None,
        )
        service = _request_handler(
            repository, ApprovedResourceCatalog((option,), targets=(target,))
        )

        await service.execute(
            RequestResourceProvisioningCommand(
                project_id=PROJECT_ID,
                request=_command(),
                idempotency_key="long-provision-key",
            )
        )

        operation = next(call[1] for call in repository.calls if call[0] == "add_operation")
        self.assertEqual(operation.deadline_at, NOW + timeout)

    async def test_environment_lifetime_caps_resource_lease_and_rejects_long_ttl(self) -> None:
        option = PostgresOption(
            version="16",
            size=ResourceSize("small", 250, 512, 1024),
            max_lifetime_seconds=7200,
            requestable=True,
            unavailable_reason=None,
        )
        repository = FakePlatformLedgerRepository()
        repository.environment_maximum_lifetime_seconds = 1800
        service = _request_handler(
            repository, ApprovedResourceCatalog((option,), targets=(available_local_target(),))
        )

        with self.assertRaises(HubApplicationError) as caught:
            await service.execute(
                RequestResourceProvisioningCommand(
                    project_id=PROJECT_ID,
                    request=_command(ttl_seconds=3600),
                    idempotency_key="too-long-for-environment",
                )
            )

        self.assertEqual(caught.exception.code, "resource_lifetime_exceeded")
        self.assertFalse(any(call[0] == "add_resource" for call in repository.calls))

        repository = FakePlatformLedgerRepository()
        repository.environment_maximum_lifetime_seconds = 1800
        service = _request_handler(
            repository, ApprovedResourceCatalog((option,), targets=(available_local_target(),))
        )
        await service.execute(
            RequestResourceProvisioningCommand(
                project_id=PROJECT_ID,
                request=_command(ttl_seconds=900),
                idempotency_key="within-environment-policy",
            )
        )
        accepted = next(call[1] for call in repository.calls if call[0] == "add_resource")
        self.assertEqual(accepted.lease.max_lifetime_seconds, 1800)

    async def test_vm_request_persists_the_approved_image_and_network_profile(self) -> None:
        target = InfrastructureTarget(
            id="aws-vm",
            name="AWS virtual machines",
            provider=InfrastructureProvider.AWS_EC2,
            capabilities=frozenset({TargetCapability.VIRTUAL_MACHINE}),
            available=True,
            configuration_reference="BACKEND_EC2_VM_*",
            capacity=Capacity(2, 4000, 4 * 1024**3, 64 * 1024**3),
        )
        option = VirtualMachineOption(
            version="al2023-2026.01",
            target_id=target.id,
            size=ResourceSize("t3.small", 2000, 2 * 1024**3, 32 * 1024**3),
            requestable=True,
            unavailable_reason=None,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        )
        repository = FakePlatformLedgerRepository()
        service = _request_handler(
            repository,
            ApprovedResourceCatalog(targets=(target,), virtual_machines=(option,)),
        )

        await service.execute(
            RequestResourceProvisioningCommand(
                project_id=PROJECT_ID,
                request=_command(
                    template_id="virtual-machine",
                    version=option.version,
                    target_id=target.id,
                    size_id=option.size.id,
                ),
                idempotency_key="vm-request",
            )
        )

        resource = next(call[1] for call in repository.calls if call[0] == "add_resource")
        self.assertIsInstance(resource.specification, VirtualMachineSpecification)
        self.assertEqual(resource.specification.image_id, option.image_id)
        self.assertEqual(resource.specification.image_owner_id, option.image_owner_id)
        self.assertEqual(resource.specification.network_profile_id, option.network_profile_id)

    async def test_unconfigured_admission_quota_is_an_unavailable_application_error(self) -> None:
        class MissingTargetQuota(FakePlatformLedgerRepository):
            async def lock_admission(self, *, project_id, resource):
                facts = await super().lock_admission(project_id=project_id, resource=resource)
                return ResourceAdmission(
                    project_id=facts.project_id,
                    environment_id=facts.environment_id,
                    target_id=facts.target_id,
                    project_usage=facts.project_usage,
                    project_exists=facts.project_exists,
                    environment_exists=facts.environment_exists,
                    environment_maximum_lifetime_seconds=(
                        facts.environment_maximum_lifetime_seconds
                    ),
                    project_limit=facts.project_limit,
                    target_usage=facts.target_usage,
                    target_limit=None,
                    accepted_at=facts.accepted_at,
                )

        option = PostgresOption(
            version="16",
            size=ResourceSize("small", 250, 512, 1024),
            max_lifetime_seconds=7200,
            requestable=True,
            unavailable_reason=None,
        )
        repository = MissingTargetQuota()
        service = _request_handler(
            repository,
            ApprovedResourceCatalog((option,), targets=(available_local_target(),)),
        )

        with self.assertRaises(HubApplicationError) as error:
            await service.execute(
                RequestResourceProvisioningCommand(
                    project_id=PROJECT_ID,
                    request=_command(),
                    idempotency_key="missing-quota",
                )
            )

        self.assertEqual(
            (error.exception.code, error.exception.kind), ("quota_unconfigured", "unavailable")
        )
        self.assertNotIn("add_resource", [call[0] for call in repository.calls])

    async def test_unsupported_version_is_422_without_acceptance(self) -> None:
        option = PostgresOption(requestable=True, unavailable_reason=None)
        repository = FakePlatformLedgerRepository()
        service = _request_handler(
            repository, ApprovedResourceCatalog((option,), targets=(available_local_target(),))
        )

        with self.assertRaises(HubApplicationError) as caught:
            await service.execute(
                RequestResourceProvisioningCommand(
                    project_id=PROJECT_ID,
                    request=_command(version="99"),
                    idempotency_key="key-1",
                )
            )

        self.assertEqual(caught.exception.kind, "invalid")
        self.assertNotIn("add_resource", [call[0] for call in repository.calls])

    async def test_replay_returns_original_ids_before_disabled_catalog_check(self) -> None:
        original = ResourceOperation.provisioning_requested(
            operation_id=UUID(int=102),
            resource_id=UUID(int=101),
            generation=1,
            now=NOW,
        )
        repository = FakePlatformLedgerRepository()
        repository.replay = original
        repository.replay_resource = _replay_resource(original.resource_id, _command())
        service = _request_handler(repository, ApprovedResourceCatalog())

        result = await service.execute(
            RequestResourceProvisioningCommand(
                project_id=PROJECT_ID,
                request=_command(),
                idempotency_key="key-1",
            )
        )

        self.assertEqual(
            result,
            AcceptedResourceRequest(
                resource_id=original.resource_id,
                operation_id=original.id,
                status=original.status,
                replayed=True,
            ),
        )
        self.assertEqual([call[0] for call in repository.calls], ["replay_request"])

    async def test_original_request_replays_after_resource_lease_renewal(self) -> None:
        option = PostgresOption(
            version="16",
            size=ResourceSize("small", 250, 512, 1024),
            max_lifetime_seconds=7200,
            requestable=True,
            unavailable_reason=None,
        )
        repository = FakePlatformLedgerRepository()
        service = _request_handler(
            repository, ApprovedResourceCatalog((option,), targets=(available_local_target(),))
        )
        command = RequestResourceProvisioningCommand(
            project_id=PROJECT_ID, request=_command(ttl_seconds=1800), idempotency_key="same-key"
        )

        first = await service.execute(command)
        resource = repository.replay_resource
        assert resource is not None
        repository.replay_resource = resource.renew(
            expected_revision=ResourceRevision(resource.revision),
            requested_expiry=NOW + timedelta(seconds=2700),
            now=NOW + timedelta(seconds=900),
        )
        replay = await service.execute(command)

        self.assertEqual(replay.resource_id, first.resource_id)
        self.assertTrue(replay.replayed)
        self.assertEqual(sum(call[0] == "add_resource" for call in repository.calls), 1)
        self.assertEqual(sum(call[0] == "add_operation" for call in repository.calls), 1)
        self.assertEqual(sum(call[0] == "schedule" for call in repository.calls), 1)

    async def test_changed_request_replay_with_same_key_conflicts_after_renewal(self) -> None:
        option = PostgresOption(
            version="16",
            size=ResourceSize("small", 250, 512, 1024),
            max_lifetime_seconds=7200,
            requestable=True,
            unavailable_reason=None,
        )
        repository = FakePlatformLedgerRepository()
        service = _request_handler(
            repository, ApprovedResourceCatalog((option,), targets=(available_local_target(),))
        )
        await service.execute(
            RequestResourceProvisioningCommand(
                project_id=PROJECT_ID,
                request=_command(ttl_seconds=1800),
                idempotency_key="same-key",
            )
        )
        resource = repository.replay_resource
        assert resource is not None
        repository.replay_resource = resource.renew(
            expected_revision=ResourceRevision(resource.revision),
            requested_expiry=NOW + timedelta(seconds=2700),
            now=NOW + timedelta(seconds=900),
        )

        with self.assertRaises(HubApplicationError) as error:
            await service.execute(
                RequestResourceProvisioningCommand(
                    project_id=PROJECT_ID,
                    request=_command(ttl_seconds=1200),
                    idempotency_key="same-key",
                )
            )

        self.assertEqual(error.exception.code, "idempotency_conflict")
        self.assertEqual(sum(call[0] == "add_resource" for call in repository.calls), 1)
        self.assertEqual(sum(call[0] == "schedule" for call in repository.calls), 1)

    async def test_legacy_replay_without_immutable_ttl_is_rejected_explicitly(self) -> None:
        repository = FakePlatformLedgerRepository()
        repository.replay = ResourceOperation.provisioning_requested(
            operation_id=UUID(int=502), resource_id=UUID(int=501), generation=1, now=NOW
        )
        repository.replay_resource = _replay_resource(repository.replay.resource_id, _command())
        repository.replay_ttl_seconds = None

        with self.assertRaises(HubApplicationError) as error:
            await _request_handler(repository, ApprovedResourceCatalog()).execute(
                RequestResourceProvisioningCommand(
                    project_id=PROJECT_ID, request=_command(), idempotency_key="legacy-key"
                )
            )

        self.assertEqual(error.exception.code, "idempotency_replay_unverifiable")
        self.assertEqual(sum(call[0] == "add_resource" for call in repository.calls), 0)

    async def test_replay_is_rechecked_after_admission_locks_are_acquired(self) -> None:
        original = ResourceOperation.provisioning_requested(
            operation_id=UUID(int=202),
            resource_id=UUID(int=201),
            generation=1,
            now=NOW,
        )
        repository = FakePlatformLedgerRepository()
        repository.replay = original
        repository.replay_resource = _replay_resource(original.resource_id, _command())
        repository.replay_after_admission = True
        service = _request_handler(
            repository,
            ApprovedResourceCatalog(
                (
                    PostgresOption(
                        version="16",
                        size=ResourceSize("small", 250, 512, 1024),
                        max_lifetime_seconds=7200,
                        requestable=True,
                        unavailable_reason=None,
                    ),
                ),
                targets=(available_local_target(),),
            ),
        )

        result = await service.execute(
            RequestResourceProvisioningCommand(
                project_id=PROJECT_ID,
                request=_command(),
                idempotency_key="key-1",
            )
        )

        self.assertEqual(result.resource_id, original.resource_id)
        self.assertEqual(result.operation_id, original.id)
        self.assertEqual(
            [call[0] for call in repository.calls],
            ["replay_request", "initialize_target_quota", "lock_admission", "replay_request"],
        )

    async def test_idempotency_conflict_propagates_without_acceptance(self) -> None:
        repository = FakePlatformLedgerRepository()
        repository.replay = ResourceOperation.provisioning_requested(
            operation_id=UUID(int=302),
            resource_id=UUID(int=301),
            generation=1,
            now=NOW,
        )
        repository.replay_hash_mismatch = True
        service = _request_handler(repository, ApprovedResourceCatalog())

        with self.assertRaises(HubApplicationError) as caught:
            await service.execute(
                RequestResourceProvisioningCommand(
                    project_id=PROJECT_ID,
                    request=_command(),
                    idempotency_key="key-1",
                )
            )

        self.assertEqual(caught.exception.kind, "conflict")
        self.assertNotIn("add_resource", [call[0] for call in repository.calls])

    async def test_incomplete_persisted_idempotency_target_is_not_replayed(self) -> None:
        repository = FakePlatformLedgerRepository()
        repository.replay = ResourceOperation.provisioning_requested(
            operation_id=UUID(int=402),
            resource_id=UUID(int=401),
            generation=1,
            now=NOW,
        )
        repository.replay_resource = _replay_resource(repository.replay.resource_id, _command())
        repository.replay_operation_missing = True
        service = _request_handler(repository, ApprovedResourceCatalog())

        with self.assertRaises(HubApplicationError) as error:
            await service.execute(
                RequestResourceProvisioningCommand(
                    project_id=PROJECT_ID,
                    request=_command(),
                    idempotency_key="key-1",
                )
            )

        self.assertEqual(error.exception.kind, "not_found")

    def test_resource_query_bounds_pagination(self) -> None:
        for invalid_limit in (False, True, 0, 101):
            with self.assertRaises(ValidationError):
                ListResourcesQuery(
                    project_id=PROJECT_ID,
                    after=None,
                    limit=invalid_limit,
                )

    async def test_project_and_resource_reads_hide_other_project_or_missing_records(self) -> None:
        repository = FakePlatformLedgerRepository()

        with self.assertRaises(HubApplicationError) as project_error:
            await GetProjectHandler(repository).execute(
                GetProjectQuery(project_id=OTHER_PROJECT_ID)
            )
        self.assertEqual(repository.calls, [("get_project", OTHER_PROJECT_ID)])
        with self.assertRaises(HubApplicationError):
            await GetProjectHandler(repository).execute(GetProjectQuery(project_id=PROJECT_ID))
        with self.assertRaises(HubApplicationError) as resource_error:
            await GetResourceHandler(repository).execute(
                GetResourceQuery(project_id=PROJECT_ID, resource_id=RESOURCE_ID)
            )
        with self.assertRaises(HubApplicationError) as operation_error:
            await GetResourceOperationHandler(repository).execute(
                GetResourceOperationQuery(project_id=PROJECT_ID, operation_id=OPERATION_ID)
            )

        self.assertEqual(
            (
                project_error.exception.kind,
                resource_error.exception.kind,
                operation_error.exception.kind,
            ),
            ("not_found", "not_found", "not_found"),
        )
        self.assertEqual(
            repository.calls,
            [
                ("get_project", OTHER_PROJECT_ID),
                ("get_project", PROJECT_ID),
                ("find_resource", RESOURCE_ID),
                ("find_operation", OPERATION_ID),
            ],
        )

    async def test_list_resources_forwards_only_bounded_page(self) -> None:
        repository = FakePlatformLedgerRepository()

        result = await ListResourcesHandler(repository).execute(
            ListResourcesQuery(
                project_id=PROJECT_ID,
                after=RESOURCE_ID,
                limit=100,
            )
        )

        self.assertEqual(result.items, ())
        self.assertEqual(repository.calls, [("list_resources", PROJECT_ID, RESOURCE_ID, 101, None)])


class CatalogApplicationTests(unittest.TestCase):
    def test_catalog_exposes_default_postgres_as_not_requestable(self) -> None:
        result = asyncio.run(
            ListCatalogHandler(ApprovedResourceCatalog()).execute(
                ListCatalogQuery(project_id=PROJECT_ID)
            )
        )

        self.assertEqual(result.project_id, PROJECT_ID)
        self.assertEqual(len(result.templates), 1)
        self.assertFalse(result.templates[0].requestable)
        self.assertEqual(result.templates[0].template_id, "postgres")

    def test_requestable_option_requires_a_configured_capable_target(self) -> None:
        with self.assertRaisesRegex(ValueError, "matching capable target"):
            ApprovedResourceCatalog((PostgresOption(requestable=True, unavailable_reason=None),))


if __name__ == "__main__":
    unittest.main()
