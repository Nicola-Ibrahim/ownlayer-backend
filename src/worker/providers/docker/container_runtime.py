"""Run immutable application images on a dedicated, network-isolated Docker target."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import re
import tempfile
from collections.abc import Callable
from typing import Any, TypeVar
from urllib.parse import unquote, urlsplit
from uuid import UUID

import docker  # type: ignore[import-untyped]
import httpx
from docker.errors import NotFound  # type: ignore[import-untyped]
from docker.tls import TLSConfig  # type: ignore[import-untyped]

from hub.domain.delivery.application_deployment import ApplicationDeployment, ApplicationEndpoint
from worker.jobs.deployments.contracts import (
    ContainerDeploymentProvider,
    DeploymentDatabaseNetwork,
    DeploymentProviderFailure,
    DeploymentRuntimeEnvironment,
)
from worker.providers.docker.registry_auth import (
    RegistryAuthenticationError,
    RegistryAuthenticator,
)
from worker.providers.docker.tls_files import write_tls_file

_ROUTE_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_TARGET_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}\Z")
_MANAGED = "devhub.managed"
_DEPLOYMENT = "devhub.deployment"
_GENERATION = "devhub.generation"
_NETWORK = "devhub.network"
_ARTIFACT = "devhub.artifact"
_RESOURCE_MANAGED = "devops-hub.managed"
_RESOURCE_INSTALLATION = "devops-hub.installation"
_RESOURCE_ID = "devops-hub.resource"
_RESOURCE_GENERATION = "devops-hub.generation"
_RESOURCE_NETWORK = "devops-hub.resource-network"
_MAX_DEPLOYMENT_LOG_BYTES = 65_536
_ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_T = TypeVar("_T")


class DockerContainerRuntime(ContainerDeploymentProvider):
    """Use a dedicated remote Engine and operator-managed HTTPS ingress.

    Each workload receives one internal-only bridge network. The ingress container
    joins that network so no host port is published. Workloads receive no mounts,
    Linux capabilities, privileges, or outbound network route. The operator must
    configure the ingress controller to honor the Traefik labels emitted here and
    expose only its TLS entrypoint.
    """

    def __init__(
        self,
        *,
        docker_url: str,
        tls_ca_pem: str,
        tls_certificate_pem: str,
        tls_private_key_pem: str,
        registry: str,
        registry_authenticator: RegistryAuthenticator,
        ingress_domain: str,
        ingress_container: str,
        routing_key: str,
        container_runtime: str,
        target_id: str,
        max_cpu_millis: int,
        max_memory_bytes: int,
    ) -> None:
        endpoint = urlsplit(docker_url)
        if (
            endpoint.scheme != "https"
            or not endpoint.hostname
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.path not in {"", "/"}
            or endpoint.query
            or endpoint.fragment
        ):
            raise ValueError("Deployment Docker target must use an authenticated HTTPS origin")
        if any(
            not isinstance(value, str) or not value.strip()
            for value in (
                tls_ca_pem,
                tls_certificate_pem,
                tls_private_key_pem,
                registry,
                ingress_container,
                routing_key,
            )
        ):
            raise ValueError(
                "Deployment runtime credentials and ingress configuration are required"
            )
        domain = ingress_domain.casefold().rstrip(".")
        labels = domain.split(".")
        if (
            len(domain) > 253
            or len(labels) < 2
            or any(_ROUTE_HOST.fullmatch(label) is None for label in labels)
            or domain.endswith((".localhost", ".local"))
        ):
            raise ValueError("Preview ingress must use a valid DNS domain")
        try:
            ipaddress.ip_address(domain)
        except ValueError:
            pass
        else:
            raise ValueError("Preview ingress must use a DNS domain, not an IP address")
        if not _TARGET_ID.fullmatch(target_id):
            raise ValueError("Deployment target identity is invalid")
        if container_runtime not in {"runsc", "kata"}:
            raise ValueError("Deployment workloads require the runsc or kata sandbox runtime")
        if (
            isinstance(max_cpu_millis, bool)
            or not isinstance(max_cpu_millis, int)
            or max_cpu_millis < 1
            or isinstance(max_memory_bytes, bool)
            or not isinstance(max_memory_bytes, int)
            or max_memory_bytes < 1
        ):
            raise ValueError("Deployment target capacity must be positive")

        self._tls_directory = tempfile.TemporaryDirectory(prefix="devhub-runtime-tls-")
        try:
            ca_path = self._write_tls_file("ca.pem", tls_ca_pem)
            certificate_path = self._write_tls_file("client.pem", tls_certificate_pem)
            private_key_path = self._write_tls_file("client-key.pem", tls_private_key_pem)
            tls = TLSConfig(
                client_cert=(certificate_path, private_key_path),
                ca_cert=ca_path,
                verify=True,
            )
            self._client = docker.DockerClient(base_url=docker_url, timeout=15, tls=tls)
        except Exception:
            self._tls_directory.cleanup()
            raise
        self._registry = registry
        if not all(
            callable(getattr(registry_authenticator, method, None))
            for method in ("credentials", "close")
        ):
            self._tls_directory.cleanup()
            self._client.close()
            raise ValueError("OCI registry authenticator is required")
        self._registry_authenticator = registry_authenticator
        self._ingress_domain = domain
        self._ingress_container = ingress_container
        self._routing_key = routing_key.encode("utf-8")
        self._container_runtime = container_runtime
        self._target_id = target_id
        self._max_cpu_millis = max_cpu_millis
        self._max_memory_bytes = max_memory_bytes

    def _write_tls_file(self, name: str, value: str) -> str:
        return write_tls_file(self._tls_directory.name, name, value)

    async def _threaded(self, operation: Callable[..., _T], *args: object) -> _T:
        task = asyncio.create_task(asyncio.to_thread(operation, *args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Keep the caller's effect guard until an in-flight Docker mutation has
            # finished; cancelling asyncio.to_thread cannot stop its SDK thread.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()
            raise

    async def deploy(
        self,
        deployment: ApplicationDeployment,
        runtime_environment: DeploymentRuntimeEnvironment,
    ) -> ApplicationEndpoint:
        if deployment.target_id != self._target_id:
            raise DeploymentProviderFailure("deployment_target_unavailable", retryable=False)
        if deployment.artifact.registry != self._registry:
            raise DeploymentProviderFailure("deployment_registry_unavailable", retryable=False)
        configured_names = {item.name for item in deployment.specification.environment}
        environment = dict(runtime_environment.variables)
        if configured_names != environment.keys():
            raise DeploymentProviderFailure("deployment_environment_unavailable", retryable=False)
        if (
            deployment.specification.resources.cpu_millis > self._max_cpu_millis
            or deployment.specification.resources.memory_bytes > self._max_memory_bytes
        ):
            raise DeploymentProviderFailure("deployment_capacity_exceeded", retryable=False)
        database_url = next(
            (value for name, value in runtime_environment.variables if name == "DATABASE_URL"),
            None,
        )
        if bool(runtime_environment.database_networks) != (database_url is not None):
            raise DeploymentProviderFailure("deployment_dependency_unavailable", retryable=False)
        for dependency in runtime_environment.database_networks:
            parsed_database_url = urlsplit(database_url or "")
            if (
                dependency.target_id != self._target_id
                or parsed_database_url.hostname != dependency.network_alias
                or parsed_database_url.port != 5432
            ):
                raise DeploymentProviderFailure(
                    "deployment_dependency_target_unavailable", retryable=False
                )
        try:
            return await self._threaded(
                self._deploy,
                deployment,
                environment,
                runtime_environment.database_networks,
            )
        except DeploymentProviderFailure:
            raise
        except Exception as error:
            raise DeploymentProviderFailure(
                "deployment_provider_unavailable", retryable=True
            ) from error

    def _deploy(
        self,
        deployment: ApplicationDeployment,
        runtime_environment: dict[str, str],
        database_networks: tuple[DeploymentDatabaseNetwork, ...] = (),
    ) -> ApplicationEndpoint:
        name = f"devhub-deploy-{deployment.id.hex}-{deployment.generation}"
        network_name = name
        image_reference = (
            f"{deployment.artifact.registry}/{deployment.artifact.image_repository}"
            f"@{deployment.artifact.digest}"
        )
        labels = self._deployment_labels(deployment)
        route_reference = hmac.new(
            self._routing_key,
            f"{deployment.id}:{deployment.generation}".encode("ascii"),
            hashlib.sha256,
        ).hexdigest()[:32]
        route_host = f"{route_reference}.{self._ingress_domain}"
        container = self._existing_container(name)
        if container is not None:
            self._verify_container(container, deployment, labels, runtime_environment)
            container.reload()
            if container.status != "running":
                container.start()
            self._connect_ingress(network_name)
            self._connect_database_networks(network_name, deployment, database_networks)
            return ApplicationEndpoint(f"https://{route_host}", route_reference)

        try:
            credentials = self._registry_authenticator.credentials()
        except RegistryAuthenticationError as error:
            raise DeploymentProviderFailure(error.code, retryable=True) from None
        self._client.images.pull(
            image_reference,
            auth_config={"username": credentials.username, "password": credentials.password},
        )
        network = self._client.networks.create(
            name=network_name,
            driver="bridge",
            internal=True,
            attachable=False,
            labels=labels,
        )
        container = None
        try:
            self._connect_ingress(network_name)
            self._connect_database_networks(network_name, deployment, database_networks)
            container = self._client.containers.create(
                image=image_reference,
                name=name,
                detach=True,
                user="65532:65532",
                environment=runtime_environment,
                labels=labels,
                network=network_name,
                runtime=self._container_runtime,
                mem_limit=deployment.specification.resources.memory_bytes,
                memswap_limit=deployment.specification.resources.memory_bytes,
                nano_cpus=deployment.specification.resources.cpu_millis * 1_000_000,
                pids_limit=256,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                read_only=True,
                tmpfs={"/tmp": "rw,noexec,nosuid,size=64m"},
                init=True,
            )
            container.start()
        except Exception:
            if container is not None:
                try:
                    container.remove(force=True, v=True)
                except Exception:
                    pass
            try:
                network.disconnect(self._ingress_container, force=True)
            except Exception:
                pass
            try:
                self._disconnect_database_networks(network, deployment)
            except Exception:
                pass
            try:
                network.remove()
            except Exception:
                pass
            raise
        return ApplicationEndpoint(f"https://{route_host}", route_reference)

    def _deployment_labels(self, deployment: ApplicationDeployment) -> dict[str, str]:
        route_reference = hmac.new(
            self._routing_key,
            f"{deployment.id}:{deployment.generation}".encode("ascii"),
            hashlib.sha256,
        ).hexdigest()[:32]
        route_name = f"devhub-{route_reference}"
        route_host = f"{route_reference}.{self._ingress_domain}"
        network_name = f"devhub-deploy-{deployment.id.hex}-{deployment.generation}"
        return {
            _MANAGED: "application-deployment",
            _DEPLOYMENT: str(deployment.id),
            _GENERATION: str(deployment.generation),
            _NETWORK: network_name,
            _ARTIFACT: deployment.artifact.digest,
            "devhub.project": str(deployment.project_id),
            "devhub.repository": str(deployment.repository_id),
            "devhub.target": self._target_id,
            "traefik.enable": "true",
            "traefik.docker.network": network_name,
            f"traefik.http.routers.{route_name}.rule": f"Host(`{route_host}`)",
            f"traefik.http.routers.{route_name}.entrypoints": "websecure",
            f"traefik.http.routers.{route_name}.tls": "true",
            f"traefik.http.routers.{route_name}.service": route_name,
            f"traefik.http.services.{route_name}.loadbalancer.server.port": str(
                deployment.specification.port
            ),
            f"traefik.http.services.{route_name}.loadbalancer.healthcheck.path": (
                deployment.specification.health_check.path
            ),
            f"traefik.http.services.{route_name}.loadbalancer.healthcheck.interval": "5s",
            f"traefik.http.services.{route_name}.loadbalancer.healthcheck.timeout": (
                f"{deployment.specification.health_check.timeout_seconds}s"
            ),
        }

    async def healthy(self, deployment: ApplicationDeployment) -> bool:
        endpoint = deployment.endpoint
        if endpoint is None:
            return False
        if deployment.target_id != self._target_id:
            raise DeploymentProviderFailure("deployment_target_unavailable", retryable=False)
        expected_route = hmac.new(
            self._routing_key,
            f"{deployment.id}:{deployment.generation}".encode("ascii"),
            hashlib.sha256,
        ).hexdigest()[:32]
        parsed_endpoint = urlsplit(endpoint.url)
        if (
            endpoint.routing_reference != expected_route
            or parsed_endpoint.hostname != f"{expected_route}.{self._ingress_domain}"
            or parsed_endpoint.path not in {"", "/"}
        ):
            raise DeploymentProviderFailure("deployment_endpoint_invalid", retryable=False)
        try:
            running = await self._threaded(self._verify_running_isolation, deployment)
        except DeploymentProviderFailure:
            raise
        except Exception as error:
            raise DeploymentProviderFailure(
                "deployment_provider_unavailable", retryable=True
            ) from error
        if not running:
            return False
        url = f"{endpoint.url}{deployment.specification.health_check.path}"
        try:
            async with httpx.AsyncClient(
                timeout=deployment.specification.health_check.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = await client.get(url)
                return 200 <= response.status_code < 300
        except httpx.HTTPError:
            return False

    def _verify_running_isolation(self, deployment: ApplicationDeployment) -> bool:
        name = f"devhub-deploy-{deployment.id.hex}-{deployment.generation}"
        container = self._existing_container(name)
        if container is None:
            return False
        container.reload()
        self._verify_container(
            container,
            deployment,
            self._deployment_labels(deployment),
            runtime_environment=None,
        )
        network = self._client.networks.get(name)
        network.reload()
        attributes = network.attrs or {}
        containers = attributes.get("Containers") or {}
        attached_names = {
            item["Name"]
            for item in containers.values()
            if isinstance(item, dict) and isinstance(item.get("Name"), str)
        }
        if len(attached_names) != len(containers):
            raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
        if attributes.get("Internal") is not True or attributes.get(
            "Labels"
        ) != self._deployment_labels(deployment):
            raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
        expected_resource_ids = {
            variable.secret_reference.id
            for variable in deployment.specification.environment
            if variable.secret_reference is not None
        }
        database_names = set()
        for attached_name in attached_names - {self._ingress_container, name}:
            if not attached_name.startswith("dh-"):
                raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
            database = self._existing_container(attached_name)
            if database is None:
                raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
            resource_id = self._verify_resource_container(database)
            if resource_id not in expected_resource_ids:
                raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
            database_names.add(attached_name)
            self._verify_resource_network_alias(network, attached_name, resource_id)
        if len(database_names) != len(expected_resource_ids) or attached_names != {
            self._ingress_container,
            name,
            *database_names,
        }:
            raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
        return bool(container.status == "running")

    async def retire_superseded(self, deployment: ApplicationDeployment) -> bool:
        try:
            await self._threaded(self._remove_old_generations, deployment)
            return True
        except Exception as error:
            raise DeploymentProviderFailure(
                "deployment_cleanup_unavailable", retryable=True
            ) from error

    async def delete(self, deployment: ApplicationDeployment) -> bool:
        try:
            return await self._threaded(self._delete, deployment)
        except Exception as error:
            raise DeploymentProviderFailure(
                "deployment_cleanup_unavailable", retryable=True
            ) from error

    async def logs(self, deployment: ApplicationDeployment) -> str:
        if deployment.target_id != self._target_id:
            raise DeploymentProviderFailure("deployment_target_unavailable", retryable=False)
        try:
            return await self._threaded(self._logs, deployment)
        except DeploymentProviderFailure:
            raise
        except Exception as error:
            raise DeploymentProviderFailure(
                "deployment_logs_unavailable", retryable=True
            ) from error

    def _logs(self, deployment: ApplicationDeployment) -> str:
        name = f"devhub-deploy-{deployment.id.hex}-{deployment.generation}"
        container = self._existing_container(name)
        if container is None:
            return ""
        container.reload()
        labels = getattr(container, "labels", {})
        expected = {
            _MANAGED: "application-deployment",
            _DEPLOYMENT: str(deployment.id),
            _GENERATION: str(deployment.generation),
            _ARTIFACT: deployment.artifact.digest,
            "devhub.project": str(deployment.project_id),
            "devhub.repository": str(deployment.repository_id),
            "devhub.target": self._target_id,
        }
        if any(labels.get(key) != value for key, value in expected.items()):
            raise DeploymentProviderFailure("deployment_ownership_conflict", retryable=False)

        secret_names = {
            variable.name
            for variable in deployment.specification.environment
            if variable.secret_reference is not None
        }
        config = (getattr(container, "attrs", {}) or {}).get("Config") or {}
        configured_environment = config.get("Env") or ()
        secret_values: set[str] = set()
        for item in configured_environment:
            if not isinstance(item, str) or "=" not in item:
                raise DeploymentProviderFailure("deployment_environment_conflict", retryable=False)
            environment_name, value = item.split("=", 1)
            if environment_name not in secret_names or not value:
                continue
            secret_values.add(value)
            try:
                parsed = urlsplit(value)
                for component in (parsed.username, parsed.password):
                    if component:
                        secret_values.add(component)
                        secret_values.add(unquote(component))
            except ValueError:
                # The exact injected value is still redacted if it is not a URL.
                pass
        if secret_names - {
            item.split("=", 1)[0]
            for item in configured_environment
            if isinstance(item, str) and "=" in item
        }:
            raise DeploymentProviderFailure("deployment_environment_conflict", retryable=False)

        retention_limit = _MAX_DEPLOYMENT_LOG_BYTES + max(
            (len(value.encode("utf-8")) for value in secret_values), default=0
        )
        output = bytearray()
        for chunk in container.logs(tail=100, stream=True, follow=False, timestamps=True):
            if not isinstance(chunk, bytes):
                continue
            output.extend(chunk[-retention_limit:])
            if len(output) > retention_limit:
                del output[:-retention_limit]
        text = _ANSI_ESCAPE.sub("", output.decode("utf-8", errors="replace"))
        normalized = "".join(
            character
            for character in text
            if character in "\n\r\t" or ord(character) >= 32 and ord(character) != 127
        )
        for secret in sorted(secret_values, key=len, reverse=True):
            normalized = normalized.replace(secret, "[REDACTED]")
        encoded = normalized.encode("utf-8", errors="replace")
        return encoded[-_MAX_DEPLOYMENT_LOG_BYTES:].decode("utf-8", errors="ignore")

    def _delete(self, deployment: ApplicationDeployment) -> bool:
        filters = {"label": f"{_DEPLOYMENT}={deployment.id}"}
        containers = self._owned_containers(deployment, filters)
        networks = self._owned_networks(deployment, filters)
        for container, _ in containers:
            container.remove(force=True, v=True)
        for network, _ in networks:
            try:
                self._disconnect_database_networks(network, deployment)
            except NotFound:
                pass
            network.remove()
        return not self._owned_containers(deployment, filters) and not self._owned_networks(
            deployment, filters
        )

    def _remove_old_generations(self, deployment: ApplicationDeployment) -> None:
        filters = {"label": f"{_DEPLOYMENT}={deployment.id}"}
        containers = self._owned_containers(deployment, filters)
        networks = self._owned_networks(deployment, filters)
        for container, generation in containers:
            if generation < deployment.generation:
                container.remove(force=True, v=True)
        for network, generation in networks:
            if generation < deployment.generation:
                try:
                    self._disconnect_database_networks(network, deployment)
                except NotFound:
                    pass
                network.remove()

    def _owned_containers(
        self, deployment: ApplicationDeployment, filters: dict[str, str]
    ) -> list[tuple[Any, int]]:
        owned = []
        for container in self._client.containers.list(all=True, filters=filters):
            container.reload()
            generation = self._managed_generation(
                deployment,
                name=getattr(container, "name", None),
                labels=getattr(container, "labels", {}),
            )
            owned.append((container, generation))
        return owned

    def _owned_networks(
        self, deployment: ApplicationDeployment, filters: dict[str, str]
    ) -> list[tuple[Any, int]]:
        owned = []
        for network in self._client.networks.list(filters=filters):
            network.reload()
            attributes = network.attrs or {}
            labels = attributes.get("Labels") or {}
            name = getattr(network, "name", None) or attributes.get("Name")
            generation = self._managed_generation(deployment, name=name, labels=labels)
            owned.append((network, generation))
        return owned

    def _managed_generation(
        self, deployment: ApplicationDeployment, *, name: object, labels: Any
    ) -> int:
        if not isinstance(labels, dict):
            raise DeploymentProviderFailure("deployment_ownership_conflict", retryable=False)
        try:
            generation = int(labels.get(_GENERATION, ""))
        except (TypeError, ValueError):
            raise DeploymentProviderFailure(
                "deployment_ownership_conflict", retryable=False
            ) from None
        expected_name = f"devhub-deploy-{deployment.id.hex}-{generation}"
        if (
            generation < 1
            or name != expected_name
            or labels.get(_MANAGED) != "application-deployment"
            or labels.get(_DEPLOYMENT) != str(deployment.id)
            or labels.get(_GENERATION) != str(generation)
            or labels.get(_NETWORK) != expected_name
            or labels.get("devhub.project") != str(deployment.project_id)
            or labels.get("devhub.repository") != str(deployment.repository_id)
            or labels.get("devhub.target") != self._target_id
        ):
            raise DeploymentProviderFailure("deployment_ownership_conflict", retryable=False)
        return generation

    def _connect_database_networks(
        self,
        network_name: str,
        deployment: ApplicationDeployment,
        dependencies: tuple[DeploymentDatabaseNetwork, ...],
    ) -> None:
        if not dependencies:
            return
        network = self._client.networks.get(network_name)
        network.reload()
        if network.attrs.get("Internal") is not True or network.attrs.get(
            "Labels"
        ) != self._deployment_labels(deployment):
            raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
        for dependency in dependencies:
            if dependency.target_id != self._target_id:
                raise DeploymentProviderFailure(
                    "deployment_dependency_target_unavailable", retryable=False
                )
            container = self._existing_container(dependency.provider_id)
            if container is None:
                raise DeploymentProviderFailure("deployment_dependency_unavailable", retryable=True)
            resource_id = self._verify_resource_container(container)
            labels = container.labels
            if (
                resource_id != dependency.resource_id
                or labels.get(_RESOURCE_INSTALLATION) != str(dependency.installation_id)
                or labels.get(_RESOURCE_GENERATION) != str(dependency.generation)
            ):
                raise DeploymentProviderFailure(
                    "deployment_dependency_unavailable", retryable=False
                )
            attached = self._network_container_entry(network, dependency.provider_id)
            if attached is None:
                network.connect(container, aliases=[dependency.network_alias])
            else:
                aliases = attached.get("Aliases") or ()
                if dependency.network_alias not in aliases:
                    raise DeploymentProviderFailure(
                        "deployment_dependency_unavailable", retryable=False
                    )
            network.reload()
            self._verify_resource_network_alias(
                network, dependency.provider_id, dependency.resource_id
            )

    def _verify_resource_container(self, container: Any) -> UUID:
        container.reload()
        labels = getattr(container, "labels", {})
        if not isinstance(labels, dict) or labels.get(_RESOURCE_MANAGED) != "true":
            raise DeploymentProviderFailure("deployment_dependency_unavailable", retryable=False)
        try:
            installation_id = UUID(labels[_RESOURCE_INSTALLATION])
            resource_id = UUID(labels[_RESOURCE_ID])
            generation = int(labels[_RESOURCE_GENERATION])
        except (KeyError, TypeError, ValueError):
            raise DeploymentProviderFailure(
                "deployment_dependency_unavailable", retryable=False
            ) from None
        provider_id = f"dh-{installation_id.hex[:8]}-{resource_id.hex}"
        resource_network_name = f"{provider_id}-network"
        container_networks = container.attrs.get("NetworkSettings", {}).get("Networks") or {}
        if (
            getattr(container, "name", None) != provider_id
            or generation < 1
            or container.attrs.get("HostConfig", {}).get("NetworkMode") != resource_network_name
            or resource_network_name not in container_networks
        ):
            raise DeploymentProviderFailure("deployment_dependency_unavailable", retryable=False)
        expected_labels = {
            _RESOURCE_MANAGED: "true",
            _RESOURCE_INSTALLATION: str(installation_id),
            _RESOURCE_ID: str(resource_id),
            _RESOURCE_GENERATION: str(generation),
            _RESOURCE_NETWORK: resource_network_name,
        }
        for network_name in container_networks:
            try:
                network = self._client.networks.get(network_name)
            except NotFound:
                raise DeploymentProviderFailure(
                    "deployment_dependency_unavailable", retryable=True
                ) from None
            network.reload()
            attributes = network.attrs or {}
            labels = attributes.get("Labels") or {}
            if attributes.get("Internal") is not True:
                raise DeploymentProviderFailure(
                    "deployment_dependency_unavailable", retryable=False
                )
            if network_name == resource_network_name:
                if labels != expected_labels:
                    raise DeploymentProviderFailure(
                        "deployment_dependency_unavailable", retryable=False
                    )
            elif (
                labels.get(_MANAGED) != "application-deployment"
                or labels.get(_NETWORK) != network_name
                or labels.get("devhub.target") != self._target_id
            ):
                raise DeploymentProviderFailure(
                    "deployment_dependency_unavailable", retryable=False
                )
        return resource_id

    @staticmethod
    def _network_container_entry(network: Any, container_name: str) -> dict[str, Any] | None:
        containers = network.attrs.get("Containers") or {}
        for container in containers.values():
            if isinstance(container, dict) and container.get("Name") == container_name:
                return container
        return None

    def _verify_resource_network_alias(
        self, network: Any, container_name: str, resource_id: UUID
    ) -> None:
        entry = self._network_container_entry(network, container_name)
        if entry is None or f"postgres-{resource_id.hex}" not in (entry.get("Aliases") or ()):
            raise DeploymentProviderFailure("deployment_dependency_unavailable", retryable=False)

    def _disconnect_database_networks(
        self, network: Any, deployment: ApplicationDeployment
    ) -> None:
        network.reload()
        attributes = network.attrs or {}
        network_name = getattr(network, "name", None) or attributes.get("Name")
        self._managed_generation(
            deployment,
            name=network_name,
            labels=attributes.get("Labels") or {},
        )
        application_name = network_name
        containers = network.attrs.get("Containers") or {}
        for entry in tuple(containers.values()):
            if not isinstance(entry, dict):
                raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
            name = entry.get("Name")
            if name == self._ingress_container:
                network.disconnect(name, force=True)
                continue
            if name == application_name:
                network.disconnect(name, force=True)
                continue
            if not isinstance(name, str):
                raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
            container = self._existing_container(name)
            if container is None:
                network.disconnect(name, force=True)
                continue
            resource_id = self._verify_resource_container(container)
            self._verify_resource_network_alias(network, name, resource_id)
            network.disconnect(name, force=True)

    def _connect_ingress(self, network_name: str) -> None:
        network = self._client.networks.get(network_name)
        network.reload()
        if network.attrs.get("Internal") is not True:
            raise DeploymentProviderFailure("deployment_network_not_isolated", retryable=False)
        containers = network.attrs.get("Containers") or {}
        if any(
            container.get("Name") == self._ingress_container for container in containers.values()
        ):
            return
        network.connect(self._ingress_container)

    def _existing_container(self, name: str) -> Any | None:
        try:
            return self._client.containers.get(name)
        except NotFound:
            return None

    def _verify_container(
        self,
        container: Any,
        deployment: ApplicationDeployment,
        labels: dict[str, str],
        runtime_environment: dict[str, str] | None,
    ) -> None:
        container.reload()
        observed_labels = container.labels
        if observed_labels != labels:
            raise DeploymentProviderFailure("deployment_identity_conflict", retryable=False)
        if container.attrs.get("Config", {}).get("Image") != (
            f"{deployment.artifact.registry}/{deployment.artifact.image_repository}"
            f"@{deployment.artifact.digest}"
        ):
            raise DeploymentProviderFailure("deployment_artifact_conflict", retryable=False)
        config = container.attrs.get("Config", {})
        observed_environment = {}
        for item in config.get("Env") or ():
            if not isinstance(item, str) or "=" not in item:
                raise DeploymentProviderFailure("deployment_environment_conflict", retryable=False)
            name, value = item.split("=", 1)
            observed_environment[name] = value
        if runtime_environment is not None and observed_environment != runtime_environment:
            raise DeploymentProviderFailure("deployment_environment_conflict", retryable=False)
        host_config = container.attrs.get("HostConfig", {})
        networks = container.attrs.get("NetworkSettings", {}).get("Networks", {})
        if (
            config.get("User") != "65532:65532"
            or host_config.get("ReadonlyRootfs") is not True
            or host_config.get("CapDrop") != ["ALL"]
            or host_config.get("CapAdd") not in (None, [])
            or host_config.get("SecurityOpt") != ["no-new-privileges:true"]
            or host_config.get("PortBindings") not in (None, {})
            or host_config.get("Binds") not in (None, [])
            or host_config.get("Mounts") not in (None, [])
            or host_config.get("Devices") not in (None, [])
            or host_config.get("DeviceRequests") not in (None, [])
            or host_config.get("VolumesFrom") not in (None, [])
            or host_config.get("Links") not in (None, [])
            or host_config.get("Privileged") is not False
            or host_config.get("NetworkMode") != labels[_NETWORK]
            or host_config.get("Runtime") != self._container_runtime
            or host_config.get("Init") is not True
            or host_config.get("Tmpfs") != {"/tmp": "rw,noexec,nosuid,size=64m"}
            or host_config.get("PidMode") not in (None, "")
            or host_config.get("IpcMode") not in (None, "", "private")
            or host_config.get("UTSMode") not in (None, "", "private")
            or host_config.get("CgroupnsMode") not in (None, "", "private")
            or host_config.get("UsernsMode") not in (None, "")
            or host_config.get("Memory") != deployment.specification.resources.memory_bytes
            or host_config.get("MemorySwap") != deployment.specification.resources.memory_bytes
            or host_config.get("NanoCpus")
            != deployment.specification.resources.cpu_millis * 1_000_000
            or not isinstance(host_config.get("PidsLimit"), int)
            or host_config.get("PidsLimit") > 256
            or set(networks) != {labels[_NETWORK]}
        ):
            raise DeploymentProviderFailure("deployment_security_conflict", retryable=False)

    def close(self) -> None:
        try:
            self._client.close()
        finally:
            try:
                self._registry_authenticator.close()
            finally:
                self._tls_directory.cleanup()
