import asyncio
import threading
from dataclasses import replace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from docker.errors import NotFound

from hub.domain.delivery.specification import (
    DatabaseDependency,
    RuntimeVariable,
    SecretReference,
)
from ownlayer_contracts.delivery import (
    DeploymentEndpointContext,
    DeploymentRuntimeContext,
    DeploymentRuntimeVariableContext,
)
from tests.unit.deployment_fixtures import requested_deployment
from worker.jobs.deployments.contracts import (
    DeploymentDatabaseNetwork,
    DeploymentProviderFailure,
    DeploymentRuntimeEnvironment,
)
from worker.providers.docker.container_runtime import DockerContainerRuntime
from worker.providers.docker.registry_auth import (
    RegistryCredentials,
    StaticRegistryAuthenticator,
)


class NetworkFake:
    def __init__(self, *, name: str | None = None, labels: dict[str, str] | None = None) -> None:
        self.attrs = {
            "Internal": True,
            "Containers": {"ingress-id": {"Name": "trusted-ingress"}},
            "Name": name,
            "Labels": labels or {},
        }
        self.name = name
        self.removed = False
        self.disconnected: list[tuple[str, bool]] = []

    def reload(self) -> None:
        return

    def connect(self, container, aliases: list[str] | None = None) -> None:
        name = getattr(container, "name", container)
        self.attrs["Containers"][f"container-{name}"] = {
            "Name": name,
            "Aliases": aliases or [],
        }
        if hasattr(container, "attrs"):
            container.attrs["NetworkSettings"]["Networks"][self.name] = {}

    def disconnect(self, name: str, force: bool) -> None:
        self.disconnected.append((name, force))
        for key, entry in tuple(self.attrs["Containers"].items()):
            if entry.get("Name") == name:
                self.attrs["Containers"].pop(key)

    def remove(self) -> None:
        self.removed = True


class ContainerFake:
    def __init__(
        self,
        *,
        image: str,
        name: str,
        labels: dict[str, str],
        environment: dict[str, str] | None = None,
    ) -> None:
        self.name = name
        self.labels = labels
        self.status = "created"
        self.attrs = {
            "Config": {
                "Image": image,
                "User": "65532:65532",
                "Env": [f"{name}={value}" for name, value in (environment or {}).items()],
            },
            "HostConfig": {
                "ReadonlyRootfs": True,
                "CapDrop": ["ALL"],
                "CapAdd": None,
                "SecurityOpt": ["no-new-privileges:true"],
                "PortBindings": None,
                "Binds": None,
                "Mounts": None,
                "Devices": None,
                "DeviceRequests": None,
                "VolumesFrom": None,
                "Links": None,
                "Privileged": False,
                "NetworkMode": labels["devhub.network"],
                "Runtime": "runsc",
                "Init": True,
                "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=64m"},
                "PidMode": "",
                "IpcMode": "private",
                "UTSMode": "private",
                "CgroupnsMode": "private",
                "UsernsMode": "",
                "Memory": 536870912,
                "MemorySwap": 536870912,
                "NanoCpus": 500000000,
                "PidsLimit": 256,
            },
            "NetworkSettings": {"Networks": {labels["devhub.network"]: {}}},
        }
        self.removed = False
        self.log_output = b"starting application\n"
        self.log_arguments = None

    def reload(self) -> None:
        return

    def start(self) -> None:
        self.status = "running"

    def logs(self, **kwargs):
        self.log_arguments = kwargs
        return iter((self.log_output,))

    def remove(self, *, force: bool, v: bool) -> None:
        self.removed = True


class ResourceContainerFake:
    def __init__(self, dependency: DeploymentDatabaseNetwork) -> None:
        self.name = dependency.provider_id
        self.labels = {
            "devops-hub.managed": "true",
            "devops-hub.installation": str(dependency.installation_id),
            "devops-hub.resource": str(dependency.resource_id),
            "devops-hub.generation": str(dependency.generation),
        }
        self.attrs = {
            "HostConfig": {"NetworkMode": f"{dependency.provider_id}-network"},
            "NetworkSettings": {"Networks": {f"{dependency.provider_id}-network": {}}},
        }

    def reload(self) -> None:
        return


class DockerFake:
    def __init__(self) -> None:
        self.images = Mock()
        self.images.pull = Mock()
        self.network = NetworkFake()
        self.networks = Mock()
        self.networks.create.side_effect = self.create_network
        self.networks.get.side_effect = self.get_network
        self.networks.list.return_value = []
        self.named_networks: dict[str, NetworkFake] = {}
        self.container: ContainerFake | None = None
        self.other_containers: dict[str, object] = {}
        self.containers = Mock()
        self.containers.list.return_value = []
        self.containers.create.side_effect = self.create_container
        self.containers.get.side_effect = self.get_container

    def create_network(self, *, name: str, internal: bool, labels: dict[str, str], **_kwargs):
        self.network.name = name
        self.network.attrs["Name"] = name
        self.network.attrs["Internal"] = internal
        self.network.attrs["Labels"] = labels
        self.named_networks[name] = self.network
        return self.network

    def get_network(self, name: str):
        if name in self.named_networks:
            return self.named_networks[name]
        if self.network.name == name or self.network.attrs.get("Name") == name:
            return self.network
        raise NotFound("missing network")

    def get_container(self, name: str):
        if (
            self.container is not None
            and self.container.name == name
            and not self.container.removed
        ):
            return self.container
        if name in self.other_containers:
            return self.other_containers[name]
        raise NotFound("missing container")

    def create_container(self, **kwargs) -> ContainerFake:
        self.create_arguments = kwargs
        self.container = ContainerFake(
            image=kwargs["image"],
            name=kwargs["name"],
            labels=kwargs["labels"],
            environment=kwargs["environment"],
        )
        self.container.attrs["HostConfig"]["Memory"] = kwargs["mem_limit"]
        self.container.attrs["HostConfig"]["MemorySwap"] = kwargs["memswap_limit"]
        self.container.attrs["HostConfig"]["NanoCpus"] = kwargs["nano_cpus"]
        self.container.attrs["NetworkSettings"]["Networks"] = {kwargs["network"]: {}}
        self.network.attrs["Containers"][f"application-{self.container.name}"] = {
            "Name": self.container.name,
            "Aliases": [],
        }
        return self.container


def runtime(client: DockerFake, authenticator=None) -> DockerContainerRuntime:
    provider = DockerContainerRuntime.__new__(DockerContainerRuntime)
    provider._client = client
    provider._registry = "registry.example.test"
    provider._registry_authenticator = authenticator or StaticRegistryAuthenticator(
        "puller", "hidden"
    )
    provider._ingress_domain = "preview.example.test"
    provider._ingress_container = "trusted-ingress"
    provider._routing_key = b"r" * 32
    provider._container_runtime = "runsc"
    provider._target_id = "deployment-target"
    provider._max_cpu_millis = 2000
    provider._max_memory_bytes = 2_000_000_000
    return provider


def execution_context(deployment, *, status: str = "deploying") -> DeploymentRuntimeContext:
    endpoint = deployment.endpoint
    return DeploymentRuntimeContext(
        deployment_id=deployment.id,
        project_id=deployment.project_id,
        environment_id=deployment.environment_id,
        repository_id=deployment.repository_id,
        build_id=deployment.build_id,
        generation=deployment.generation,
        version=deployment.version,
        attempt=deployment.attempts,
        status=status,
        target_id=deployment.target_id,
        image_registry=deployment.artifact.registry,
        image_repository=deployment.artifact.image_repository,
        image_digest=deployment.artifact.digest,
        source_commit_sha=deployment.artifact.source_revision.commit_sha,
        configuration_digest=deployment.artifact.configuration_digest,
        service_name=deployment.specification.service_name,
        port=deployment.specification.port,
        cpu_millis=deployment.specification.resources.cpu_millis,
        memory_bytes=deployment.specification.resources.memory_bytes,
        health_path=deployment.specification.health_check.path,
        health_timeout_seconds=deployment.specification.health_check.timeout_seconds,
        endpoint=(
            None
            if status != "verifying"
            else DeploymentEndpointContext(
                url=endpoint.url if endpoint else "https://preview.example.test",
                routing_reference=endpoint.routing_reference if endpoint else "route-123",
            )
        ),
        database_version=(
            deployment.specification.dependencies[0].version
            if deployment.specification.dependencies
            else "16"
            if any(
                item.secret_reference is not None for item in deployment.specification.environment
            )
            else None
        ),
        variables=tuple(
            DeploymentRuntimeVariableContext(
                name=item.name,
                public_value=item.public_value,
                resource_id=(None if item.secret_reference is None else item.secret_reference.id),
            )
            for item in deployment.specification.environment
        ),
    )


def test_runtime_pulls_digest_and_creates_private_limited_container():
    client = DockerFake()
    provider = runtime(client)
    deployment = requested_deployment()

    endpoint = provider._deploy(execution_context(deployment), {})

    image = (
        f"{deployment.artifact.registry}/{deployment.artifact.image_repository}"
        f"@{deployment.artifact.digest}"
    )
    client.images.pull.assert_called_once_with(
        image, auth_config={"username": "puller", "password": "hidden"}
    )
    client.networks.create.assert_called_once()
    assert client.networks.create.call_args.kwargs["internal"] is True
    assert client.networks.create.call_args.kwargs["attachable"] is False
    assert client.container is not None
    args = client.create_arguments
    assert args["image"] == image
    assert args["user"] == "65532:65532"
    assert args["cap_drop"] == ["ALL"]
    assert args["read_only"] is True
    assert args["security_opt"] == ["no-new-privileges:true"]
    assert args["mem_limit"] == deployment.specification.resources.memory_bytes
    assert args["memswap_limit"] == deployment.specification.resources.memory_bytes
    assert args["nano_cpus"] == deployment.specification.resources.cpu_millis * 1_000_000
    assert args["network"] == client.networks.create.call_args.kwargs["name"]
    assert args["runtime"] == "runsc"
    assert "ports" not in args
    assert "port_bindings" not in args
    assert endpoint.url.startswith("https://")


def test_runtime_fetches_registry_credentials_immediately_before_image_pull():
    class RefreshingAuthenticator:
        calls = 0

        def credentials(self) -> RegistryCredentials:
            self.calls += 1
            return RegistryCredentials("AWS", f"ecr-token-{self.calls}")

        def close(self) -> None:
            return

    client = DockerFake()
    authenticator = RefreshingAuthenticator()
    provider = runtime(client, authenticator)
    deployment = requested_deployment()

    provider._deploy(execution_context(deployment), {})

    client.images.pull.assert_called_once()
    assert client.images.pull.call_args.kwargs["auth_config"] == {
        "username": "AWS",
        "password": "ecr-token-1",
    }
    assert authenticator.calls == 1


@pytest.mark.parametrize("operation", ["deploy", "delete"])
def test_cancellation_waits_for_docker_mutation_thread(operation):
    async def scenario():
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        provider = runtime(DockerFake())
        deployment = requested_deployment()

        def effect(*_args):
            started.set()
            release.wait(timeout=3)
            finished.set()
            return True

        setattr(provider, f"_{operation}", effect)
        task = asyncio.create_task(
            provider.deploy(execution_context(deployment), DeploymentRuntimeEnvironment(()))
            if operation == "deploy"
            else provider.delete(execution_context(deployment, status="deleting"))
        )
        await asyncio.to_thread(started.wait, 1)
        task.cancel()
        await asyncio.sleep(0.01)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()

    asyncio.run(scenario())


def test_runtime_reads_logs_only_from_the_matching_deployment_generation():
    client = DockerFake()
    provider = runtime(client)
    deployment = requested_deployment()
    provider._deploy(execution_context(deployment), {})
    assert client.container is not None

    content = asyncio.run(provider.logs(execution_context(deployment)))

    assert content == "starting application\n"
    assert client.container.log_arguments == {
        "tail": 100,
        "stream": True,
        "follow": False,
        "timestamps": True,
    }
    client.container.labels["devhub.generation"] = "99"
    with pytest.raises(DeploymentProviderFailure, match="ownership_conflict"):
        asyncio.run(provider.logs(execution_context(deployment)))


def test_runtime_redacts_secret_environment_values_and_url_credentials_from_logs():
    client = DockerFake()
    provider = runtime(client)
    deployment = requested_deployment()
    resource_id = uuid4()
    secret_url = "postgresql://app:private@postgres.internal:5432/service"
    deployment = replace(
        deployment,
        specification=replace(
            deployment.specification,
            environment=(
                RuntimeVariable(
                    name="DATABASE_URL",
                    secret_reference=SecretReference(resource_id),
                ),
            ),
        ),
    )
    container = ContainerFake(
        image=(
            f"{deployment.artifact.registry}/{deployment.artifact.image_repository}"
            f"@{deployment.artifact.digest}"
        ),
        name=f"devhub-deploy-{deployment.id.hex}-{deployment.generation}",
        labels=provider._deployment_labels(execution_context(deployment)),
        environment={"DATABASE_URL": secret_url},
    )
    container.log_output = (
        f"connecting with {secret_url}; separate password=private and user=app\n".encode()
    )
    client.container = container

    content = provider._logs(execution_context(deployment))

    assert "[REDACTED]" in content
    assert secret_url not in content
    assert "private" not in content


def test_existing_container_with_published_ports_fails_closed():
    client = DockerFake()
    deployment = requested_deployment()
    provider = runtime(client)
    provider._deploy(execution_context(deployment), {})
    container = client.container
    assert container is not None
    container.attrs["HostConfig"]["PortBindings"] = {"8000/tcp": [{"HostPort": "8000"}]}

    with pytest.raises(DeploymentProviderFailure, match="security_conflict"):
        provider._deploy(execution_context(deployment), {})


def test_existing_container_with_changed_runtime_environment_fails_closed():
    client = DockerFake()
    deployment = requested_deployment()
    deployment = replace(
        deployment,
        specification=replace(
            deployment.specification,
            environment=(RuntimeVariable(name="LOG_LEVEL", public_value="info"),),
        ),
    )
    provider = runtime(client)
    provider._deploy(execution_context(deployment), {"LOG_LEVEL": "info"})
    container = client.container
    assert container is not None
    container.attrs["Config"]["Env"] = ["LOG_LEVEL=debug"]

    with pytest.raises(DeploymentProviderFailure, match="environment_conflict"):
        provider._deploy(execution_context(deployment), {"LOG_LEVEL": "info"})


def test_existing_container_with_extra_runtime_environment_fails_closed():
    client = DockerFake()
    deployment = requested_deployment()
    provider = runtime(client)
    provider._deploy(execution_context(deployment), {})
    assert client.container is not None
    client.container.attrs["Config"]["Env"] = ["UNDECLARED_SECRET=value"]

    with pytest.raises(DeploymentProviderFailure, match="environment_conflict"):
        provider._deploy(execution_context(deployment), {})


def test_existing_container_with_additional_router_label_fails_closed():
    client = DockerFake()
    deployment = requested_deployment()
    provider = runtime(client)
    provider._deploy(execution_context(deployment), {})
    assert client.container is not None
    client.container.labels["traefik.http.routers.attacker.rule"] = "Host(`attacker.test`)"

    with pytest.raises(DeploymentProviderFailure, match="identity_conflict"):
        provider._deploy(execution_context(deployment), {})


def _prepare_runtime_health_check(
    client: DockerFake, provider: DockerContainerRuntime, deployment
) -> None:
    provider._deploy(execution_context(deployment), {})
    assert client.container is not None
    client.container.status = "running"
    client.network.attrs["Name"] = client.container.name
    client.network.attrs["Labels"] = provider._deployment_labels(execution_context(deployment))
    client.network.attrs["Containers"] = {
        "ingress-id": {"Name": provider._ingress_container},
        "application-id": {"Name": client.container.name},
    }


def test_health_revalidates_isolated_network_and_container_sandbox():
    client = DockerFake()
    provider = runtime(client)
    deployment = requested_deployment()
    _prepare_runtime_health_check(client, provider, deployment)

    assert provider._verify_running_isolation(execution_context(deployment)) is True

    assert client.container is not None
    client.container.attrs["HostConfig"]["Runtime"] = "runc"
    with pytest.raises(DeploymentProviderFailure, match="security_conflict"):
        provider._verify_running_isolation(execution_context(deployment))


def test_health_rejects_network_that_becomes_externally_routable():
    client = DockerFake()
    provider = runtime(client)
    deployment = requested_deployment()
    _prepare_runtime_health_check(client, provider, deployment)
    client.network.attrs["Internal"] = False

    with pytest.raises(DeploymentProviderFailure, match="network_not_isolated"):
        provider._verify_running_isolation(execution_context(deployment))


def test_health_rejects_unexpected_container_attached_to_preview_network():
    client = DockerFake()
    provider = runtime(client)
    deployment = requested_deployment()
    _prepare_runtime_health_check(client, provider, deployment)
    client.network.attrs["Containers"]["other-id"] = {"Name": "unrelated-workload"}

    with pytest.raises(DeploymentProviderFailure, match="network_not_isolated"):
        provider._verify_running_isolation(execution_context(deployment))


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("CapAdd", ["SYS_ADMIN"]),
        ("SecurityOpt", ["no-new-privileges:true", "seccomp=unconfined"]),
        ("Devices", [{"PathOnHost": "/dev/sda"}]),
        ("Tmpfs", {"/tmp": "rw,exec,size=64m"}),
        ("PidMode", "host"),
        ("IpcMode", "host"),
    ],
)
def test_existing_container_with_weakened_sandbox_fails_closed(setting: str, value: object):
    client = DockerFake()
    deployment = requested_deployment()
    provider = runtime(client)
    provider._deploy(execution_context(deployment), {})
    assert client.container is not None
    client.container.attrs["HostConfig"][setting] = value

    with pytest.raises(DeploymentProviderFailure, match="security_conflict"):
        provider._deploy(execution_context(deployment), {})


def test_old_deployment_generation_is_retained_until_new_generation_is_healthy():
    client = DockerFake()
    provider = runtime(client)
    deployment = replace(requested_deployment(), generation=2)

    def managed_labels(generation: int) -> dict[str, str]:
        network_name = f"devhub-deploy-{deployment.id.hex}-{generation}"
        return {
            "devhub.managed": "application-deployment",
            "devhub.deployment": str(deployment.id),
            "devhub.generation": str(generation),
            "devhub.network": network_name,
            "devhub.project": str(deployment.project_id),
            "devhub.repository": str(deployment.repository_id),
            "devhub.target": deployment.target_id,
        }

    def managed_container(generation: int) -> ContainerFake:
        return ContainerFake(
            image="registry.example.test/old@sha256:" + "a" * 64,
            name=f"devhub-deploy-{deployment.id.hex}-{generation}",
            labels=managed_labels(generation),
        )

    previous_generation = ContainerFake(
        image="registry.example.test/old@sha256:" + "a" * 64,
        name=f"devhub-deploy-{deployment.id.hex}-1",
        labels=managed_labels(1),
    )
    current_generation = managed_container(2)
    future_generation = managed_container(3)
    client.containers.list.return_value = [
        previous_generation,
        current_generation,
        future_generation,
    ]
    old_network = NetworkFake()
    old_network.name = f"devhub-deploy-{deployment.id.hex}-1"
    old_network.attrs["Name"] = old_network.name
    old_network.attrs["Labels"] = managed_labels(1)
    current_network = NetworkFake()
    current_network.name = f"devhub-deploy-{deployment.id.hex}-2"
    current_network.attrs["Name"] = current_network.name
    current_network.attrs["Labels"] = managed_labels(2)
    client.networks.list.return_value = [old_network, current_network]

    provider._deploy(execution_context(deployment), {})
    assert previous_generation.removed is False
    assert old_network.removed is False
    assert asyncio.run(provider.retire_superseded(execution_context(deployment))) is True
    assert previous_generation.removed is True
    assert current_generation.removed is False
    assert future_generation.removed is False
    assert old_network.removed is True
    assert current_network.removed is False


def test_delete_does_not_confirm_absence_when_deployment_labels_are_unverified():
    client = DockerFake()
    provider = runtime(client)
    deployment = requested_deployment()
    owned = ContainerFake(
        image=(
            f"{deployment.artifact.registry}/{deployment.artifact.image_repository}"
            f"@{deployment.artifact.digest}"
        ),
        name=f"devhub-deploy-{deployment.id.hex}-{deployment.generation}",
        labels=provider._deployment_labels(execution_context(deployment)),
    )
    unowned = ContainerFake(
        image="registry.example.test/unowned:tag",
        name="unowned-container",
        labels={"devhub.deployment": str(deployment.id), "devhub.network": "unowned-network"},
    )
    unowned_network = NetworkFake()
    unowned_network.name = "unowned-network"
    unowned_network.attrs["Name"] = "unowned-network"
    unowned_network.attrs["Labels"] = {"devhub.deployment": str(deployment.id)}
    client.containers.list.return_value = [owned, unowned]
    client.networks.list.return_value = [unowned_network]

    with pytest.raises(DeploymentProviderFailure, match="ownership_conflict"):
        provider._delete(execution_context(deployment, status="deleting"))
    assert owned.removed is False
    assert unowned.removed is False
    assert unowned_network.removed is False


def test_retire_does_not_remove_containers_before_all_generation_ownership_is_checked():
    client = DockerFake()
    provider = runtime(client)
    deployment = replace(requested_deployment(), generation=2)
    old_name = f"devhub-deploy-{deployment.id.hex}-1"
    old_labels = provider._deployment_labels(execution_context(deployment))
    old_labels.update(
        {
            "devhub.generation": "1",
            "devhub.network": old_name,
        }
    )
    old_container = ContainerFake(
        image=(
            f"{deployment.artifact.registry}/{deployment.artifact.image_repository}"
            f"@{deployment.artifact.digest}"
        ),
        name=old_name,
        labels=old_labels,
    )
    conflicting_network = NetworkFake()
    conflicting_network.name = old_name
    conflicting_network.attrs["Name"] = old_name
    conflicting_network.attrs["Labels"] = {"devhub.deployment": str(deployment.id)}
    client.containers.list.return_value = [old_container]
    client.networks.list.return_value = [conflicting_network]

    with pytest.raises(DeploymentProviderFailure, match="ownership_conflict"):
        provider._remove_old_generations(execution_context(deployment))

    assert old_container.removed is False
    assert conflicting_network.removed is False


def test_delete_removes_only_verified_managed_deployment_objects():
    client = DockerFake()
    provider = runtime(client)
    deployment = requested_deployment()
    generation = deployment.generation
    name = f"devhub-deploy-{deployment.id.hex}-{generation}"
    labels = {
        "devhub.managed": "application-deployment",
        "devhub.deployment": str(deployment.id),
        "devhub.generation": str(generation),
        "devhub.network": name,
        "devhub.project": str(deployment.project_id),
        "devhub.repository": str(deployment.repository_id),
        "devhub.target": deployment.target_id,
    }
    owned_container = ContainerFake(
        image="registry.example.test/service@sha256:" + "a" * 64,
        name=name,
        labels=labels,
    )
    owned_network = NetworkFake()
    owned_network.name = name
    owned_network.attrs["Name"] = name
    owned_network.attrs["Labels"] = labels
    client.containers.list.side_effect = lambda **_kwargs: (
        [] if owned_container.removed else [owned_container]
    )
    client.networks.list.side_effect = lambda **_kwargs: (
        [] if owned_network.removed else [owned_network]
    )

    assert provider._delete(execution_context(deployment, status="deleting")) is True
    assert owned_container.removed is True
    assert owned_network.removed is True
    assert owned_network.disconnected == [("trusted-ingress", True)]


def test_resolved_database_connection_is_passed_only_to_the_workload_container():
    deployment = requested_deployment()
    resource_id, installation_id = uuid4(), uuid4()
    database_network = DeploymentDatabaseNetwork(
        resource_id=resource_id,
        installation_id=installation_id,
        generation=1,
        target_id=deployment.target_id,
        provider_id=f"dh-{installation_id.hex[:8]}-{resource_id.hex}",
    )
    client = DockerFake()
    provider = runtime(client)
    database_labels = {
        "devops-hub.managed": "true",
        "devops-hub.installation": str(installation_id),
        "devops-hub.resource": str(resource_id),
        "devops-hub.generation": "1",
        "devops-hub.resource-network": f"{database_network.provider_id}-network",
    }
    database_network_fake = NetworkFake(
        name=f"{database_network.provider_id}-network", labels=database_labels
    )
    client.named_networks[database_network_fake.name] = database_network_fake
    client.other_containers[database_network.provider_id] = ResourceContainerFake(database_network)
    deployment = replace(
        deployment,
        specification=replace(
            deployment.specification,
            dependencies=(DatabaseDependency("postgres", "16"),),
            environment=(
                RuntimeVariable(
                    name="DATABASE_URL",
                    secret_reference=SecretReference(resource_id),
                ),
            ),
        ),
    )

    runtime_environment = DeploymentRuntimeEnvironment(
        (
            (
                "DATABASE_URL",
                f"postgresql://app:private@{database_network.network_alias}:5432/service",
            ),
        ),
        (database_network,),
    )
    asyncio.run(provider.deploy(execution_context(deployment), runtime_environment))

    assert client.container is not None
    assert client.create_arguments["environment"] == {
        "DATABASE_URL": f"postgresql://app:private@{database_network.network_alias}:5432/service"
    }
    assert provider._network_container_entry(client.network, database_network.provider_id) == {
        "Name": database_network.provider_id,
        "Aliases": [database_network.network_alias],
    }
    client.container.status = "running"
    assert provider._verify_running_isolation(execution_context(deployment)) is True

    client.containers.list.side_effect = lambda **_kwargs: (
        [] if client.container.removed else [client.container]
    )
    client.networks.list.side_effect = lambda **_kwargs: (
        [] if client.network.removed else [client.network]
    )
    assert provider._delete(execution_context(deployment, status="deleting")) is True
    assert (database_network.provider_id, True) in client.network.disconnected
