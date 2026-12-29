"""Owned local Docker implementation of the PostgreSQL resource provider."""

from __future__ import annotations

import asyncio
import io
import ipaddress
import re
import tarfile
import tempfile
import time
from collections.abc import Callable
from typing import Any, TypeVar
from uuid import UUID

import docker  # type: ignore[import-untyped]
from docker.errors import ImageNotFound, NotFound  # type: ignore[import-untyped]
from docker.models.containers import Container  # type: ignore[import-untyped]
from docker.models.images import Image  # type: ignore[import-untyped]
from docker.models.volumes import Volume  # type: ignore[import-untyped]
from docker.tls import TLSConfig  # type: ignore[import-untyped]
from psycopg import sql

from hub.domain.resources.specification import DatabaseSpecification
from worker.jobs.resources.contracts import (
    DatabaseExecutionClaim,
    DatabaseProvider,
    DeletionObservation,
    ProviderFailure,
    ResourceProviderEndpoint,
)
from worker.providers.docker.tls_files import write_tls_file

_T = TypeVar("_T")
_MANAGED = "devops-hub.managed"
_INSTALLATION = "devops-hub.installation"
_RESOURCE = "devops-hub.resource"
_GENERATION = "devops-hub.generation"
_RESOURCE_NETWORK = "devops-hub.resource-network"
_NETWORK_MIGRATION = "devops-hub.network-migration"
_POSTGRES_PORT = "5432/tcp"
_INIT_PASSWORD_FILE = "admin_password"
_INIT_SQL_FILE = "00-init.sql"
_NETWORK_MASQUERADE_OPTION = "com.docker.network.bridge.enable_ip_masquerade"
_NETWORK_OPTIONS = {_NETWORK_MASQUERADE_OPTION: "false"}
_NETWORK_ENGINE_DEFAULTS = {
    **_NETWORK_OPTIONS,
    "com.docker.network.enable_ipv4": "true",
    "com.docker.network.enable_ipv6": "false",
}


class DockerPostgresProvider(DatabaseProvider):
    """Provision one isolated PostgreSQL container per resource using Docker.

    All names and labels derive from control-plane IDs. The API accepts no image,
    Docker name, mount, command, or port input from a developer.
    """

    def __init__(
        self,
        docker_url: str,
        image: str,
        postgres_version: str,
        advertised_host: str = "127.0.0.1",
        tls_ca_pem: str | None = None,
        tls_certificate_pem: str | None = None,
        tls_private_key_pem: str | None = None,
        bind_host: str = "127.0.0.1",
    ) -> None:
        if (
            not docker_url
            or not image
            or not advertised_host
            or re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", postgres_version) is None
        ):
            raise ValueError(
                "Docker URL, approved image, PostgreSQL version, and host are required"
            )
        self._tls_directory: tempfile.TemporaryDirectory[str] | None = None
        tls_values = (tls_ca_pem, tls_certificate_pem, tls_private_key_pem)
        if docker_url.startswith("https://"):
            if any(value is None or not value.strip() for value in tls_values):
                raise ValueError("Docker HTTPS requires complete mutual TLS material")
            try:
                bind_address = ipaddress.ip_address(bind_host)
            except ValueError:
                raise ValueError(
                    "Remote Docker database bind host must be a private IP address"
                ) from None
            if (
                not isinstance(bind_address, ipaddress.IPv4Address)
                or bind_address.is_loopback
                or bind_address.is_unspecified
                or bind_address.is_link_local
                or not bind_address.is_private
            ):
                raise ValueError("Remote Docker database bind host must be a private IP address")
            try:
                advertised_address = ipaddress.ip_address(advertised_host)
            except ValueError:
                raise ValueError(
                    "Remote Docker database advertised host must be a private IP address"
                ) from None
            if (
                not isinstance(advertised_address, ipaddress.IPv4Address)
                or advertised_address.is_loopback
                or advertised_address.is_unspecified
                or advertised_address.is_link_local
                or not advertised_address.is_private
            ):
                raise ValueError(
                    "Remote Docker database advertised host must be a private IP address"
                )
            self._tls_directory = tempfile.TemporaryDirectory(prefix="devhub-docker-tls-")
            try:
                ca_path = self._write_tls_file("ca.pem", tls_ca_pem)
                certificate_path = self._write_tls_file("client.pem", tls_certificate_pem)
                private_key_path = self._write_tls_file("client-key.pem", tls_private_key_pem)
                tls = TLSConfig(
                    client_cert=(certificate_path, private_key_path),
                    ca_cert=ca_path,
                    verify=True,
                )
            except Exception:
                self._tls_directory.cleanup()
                self._tls_directory = None
                raise
        elif docker_url.startswith("unix://") and all(value is None for value in tls_values):
            self._tls_directory = None
            try:
                bind_address = ipaddress.ip_address(bind_host)
            except ValueError:
                raise ValueError("Local Docker database bind host must be loopback") from None
            if not bind_address.is_loopback:
                raise ValueError("Local Docker database bind host must be loopback")
            tls = False
        else:
            raise ValueError("Docker endpoint must use a Unix socket or verified HTTPS transport")
        try:
            self._client = docker.DockerClient(base_url=docker_url, timeout=10, tls=tls)
        except Exception:
            if self._tls_directory is not None:
                self._tls_directory.cleanup()
            raise
        self._approved_image = image
        self._postgres_version = postgres_version
        self._advertised_host = advertised_host
        self._bind_host = bind_host

    def _write_tls_file(self, name: str, value: str | None) -> str:
        if self._tls_directory is None or value is None:
            raise ValueError("Docker TLS material is incomplete")
        return write_tls_file(self._tls_directory.name, name, value)

    def close(self) -> None:
        try:
            self._client.close()
        finally:
            if self._tls_directory is not None:
                self._tls_directory.cleanup()

    async def provision(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint:
        return await self._threaded(self._provision, claim)

    async def delete(self, claim: DatabaseExecutionClaim) -> DeletionObservation:
        return await self._threaded(self._delete, claim)

    async def inspect(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint | None:
        return await self._threaded(self._inspect, claim)

    async def discover(self, installation_id: UUID) -> tuple[UUID, ...]:
        return await self._threaded(self._discover, installation_id)

    async def _threaded(self, operation: Callable[..., _T], *args: object) -> _T:
        try:
            # Cancellation must not let the enclosing effect guard go while the SDK
            # thread can still mutate Docker. Shield, drain, then propagate cancellation.
            task = asyncio.create_task(asyncio.to_thread(operation, *args))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                # Retrieve exceptions without leaking daemon details on cancellation.
                if not task.cancelled():
                    task.exception()
                raise
        except ProviderFailure:
            raise
        except Exception:
            # Docker errors can include request, environment, or daemon details.
            # Keep the provider's public failure contract deliberately generic.
            raise ProviderFailure("provider_unavailable", True) from None

    @staticmethod
    def _labels(claim: DatabaseExecutionClaim) -> dict[str, str]:
        return {
            _MANAGED: "true",
            _INSTALLATION: str(claim.installation_id),
            _RESOURCE: str(claim.resource_id),
            _GENERATION: str(claim.generation),
        }

    @staticmethod
    def _root_name(claim: DatabaseExecutionClaim) -> str:
        return f"dh-{claim.installation_id.hex[:8]}-{claim.resource_id.hex}"

    @classmethod
    def _resource_network_name(cls, claim: DatabaseExecutionClaim) -> str:
        return f"{cls._root_name(claim)}-network"

    @classmethod
    def _network_migration_name(cls, claim: DatabaseExecutionClaim) -> str:
        return f"{cls._root_name(claim)}-network-migration"

    def _network_migration_marker(
        self, claim: DatabaseExecutionClaim, *, allow_previous_generation: bool = False
    ) -> Any | None:
        name = self._network_migration_name(claim)
        try:
            marker = self._client.volumes.get(name)
        except NotFound:
            return None
        expected = {**self._labels(claim), _NETWORK_MIGRATION: "true"}
        labels = self._object_labels(marker)
        generation_is_owned = labels.get(_GENERATION) == str(claim.generation)
        if allow_previous_generation:
            try:
                marker_generation = int(labels.get(_GENERATION, ""))
            except ValueError:
                marker_generation = 0
            generation_is_owned = 1 <= marker_generation <= claim.generation
        if (
            getattr(marker, "name", None) != name
            or labels.get(_MANAGED) != "true"
            or labels.get(_INSTALLATION) != str(claim.installation_id)
            or labels.get(_RESOURCE) != str(claim.resource_id)
            or labels.get(_NETWORK_MIGRATION) != "true"
            or not generation_is_owned
            or (not allow_previous_generation and labels != expected)
        ):
            raise ProviderFailure("ownership_conflict", False)
        return marker

    def _ensure_network_migration_marker(self, claim: DatabaseExecutionClaim) -> Any:
        marker = self._network_migration_marker(claim)
        if marker is not None:
            return marker
        name = self._network_migration_name(claim)
        labels = {**self._labels(claim), _NETWORK_MIGRATION: "true"}
        marker = self._client.volumes.create(name=name, labels=labels)
        self._require_labels(marker, labels)
        if getattr(marker, "name", None) != name or self._object_labels(marker) != labels:
            raise ProviderFailure("ownership_conflict", False)
        return marker

    def _ensure_resource_network(self, claim: DatabaseExecutionClaim) -> Any:
        name = self._resource_network_name(claim)
        labels = {**self._labels(claim), _RESOURCE_NETWORK: name}
        try:
            network = self._client.networks.get(name)
        except NotFound:
            network = self._client.networks.create(
                name=name,
                driver="bridge",
                internal=False,
                attachable=False,
                labels=labels,
                options=_NETWORK_OPTIONS,
            )
        network.reload()
        attributes = network.attrs or {}
        if (
            attributes.get("Name") != name
            or attributes.get("Labels") != labels
            or not self._resource_network_egress_is_blocked(attributes)
        ):
            raise ProviderFailure("ownership_conflict", False)
        return network

    @staticmethod
    def _resource_network_egress_is_blocked(attributes: dict[str, Any]) -> bool:
        options = attributes.get("Options") or {}
        return (
            attributes.get("Internal") is False
            and options.get(_NETWORK_MASQUERADE_OPTION) == "false"
            and all(_NETWORK_ENGINE_DEFAULTS.get(key) == value for key, value in options.items())
        )

    @staticmethod
    def _resource_network_is_legacy_internal(attributes: dict[str, Any]) -> bool:
        options = attributes.get("Options") or {}
        return attributes.get("Internal") is True and not options

    def _resource_network_is_owned(
        self, attributes: dict[str, Any], claim: DatabaseExecutionClaim
    ) -> bool:
        name = self._resource_network_name(claim)
        labels = attributes.get("Labels") or {}
        try:
            generation = int(labels.get(_GENERATION, ""))
        except (TypeError, ValueError):
            return False
        return (
            attributes.get("Name") == name
            and labels.get(_MANAGED) == "true"
            and labels.get(_INSTALLATION) == str(claim.installation_id)
            and labels.get(_RESOURCE) == str(claim.resource_id)
            and labels.get(_RESOURCE_NETWORK) == name
            and 1 <= generation <= claim.generation
        )

    def _require_resource_network(
        self, claim: DatabaseExecutionClaim, *, allow_legacy: bool = False
    ) -> Any:
        name = self._resource_network_name(claim)
        try:
            network = self._client.networks.get(name)
        except NotFound:
            raise ProviderFailure("provider_drift", False) from None
        network.reload()
        attributes = network.attrs or {}
        if (
            attributes.get("Name") != name
            or attributes.get("Labels") != {**self._labels(claim), _RESOURCE_NETWORK: name}
            or not (
                self._resource_network_egress_is_blocked(attributes)
                or (allow_legacy and self._resource_network_is_legacy_internal(attributes))
            )
        ):
            raise ProviderFailure("ownership_conflict", False)
        return network

    def _migrate_legacy_resource_network(
        self,
        claim: DatabaseExecutionClaim,
        image_id: str,
        labels: dict[str, str],
        data_name: str,
        config_name: str,
    ) -> None:
        network_name = self._resource_network_name(claim)
        try:
            network = self._client.networks.get(network_name)
        except NotFound:
            return
        network.reload()
        attributes = network.attrs or {}
        expected_labels = {**labels, _RESOURCE_NETWORK: network_name}
        if attributes.get("Name") != network_name or attributes.get("Labels") != expected_labels:
            raise ProviderFailure("ownership_conflict", False)
        if self._resource_network_egress_is_blocked(attributes):
            return
        if not self._resource_network_is_legacy_internal(attributes):
            raise ProviderFailure("ownership_conflict", False)

        root = self._root_name(claim)
        attached = tuple(
            item.get("Name")
            for item in (attributes.get("Containers") or {}).values()
            if isinstance(item, dict)
        )
        if any(name != root for name in attached):
            raise ProviderFailure("provider_network_busy", True)

        data_volume = self._volume(data_name)
        config_volume = self._volume(config_name)
        container = self._container(root)
        if container is not None:
            self._required_volume(data_name, labels)
            self._required_volume(config_name, labels)
            self._verify_container(
                container,
                claim,
                labels,
                image_id,
                data_name,
                config_name,
                allow_legacy_network=True,
                verify_port=False,
            )
            self._ensure_network_migration_marker(claim)
            container.remove(force=True)
        elif data_volume is not None or config_volume is not None:
            if data_volume is None or config_volume is None:
                raise ProviderFailure("provider_drift", False)
            self._required_volume(data_name, labels)
            self._required_volume(config_name, labels)
            self._ensure_network_migration_marker(claim)

        network.reload()
        if (network.attrs or {}).get("Containers"):
            raise ProviderFailure("provider_network_busy", True)
        network.remove()

    @staticmethod
    def _object_labels(item: Any) -> dict[str, str]:
        labels = getattr(item, "labels", None)
        if labels is not None:
            return dict(labels)
        attrs = getattr(item, "attrs", {})
        config = attrs.get("Config", {}) if isinstance(attrs, dict) else {}
        return dict(attrs.get("Labels") or config.get("Labels") or {})

    @classmethod
    def _require_labels(cls, item: Any, expected: dict[str, str]) -> None:
        labels = cls._object_labels(item)
        if any(labels.get(key) != value for key, value in expected.items()):
            raise ProviderFailure("ownership_conflict", False)

    def _validate_claim(self, claim: DatabaseExecutionClaim) -> None:
        if not isinstance(claim.specification, DatabaseSpecification):
            raise ProviderFailure("resource_type_unsupported", False)
        if claim.specification.version != self._postgres_version:
            raise ProviderFailure("database_version_unsupported", False)
        if (
            claim.generation < 1
            or claim.specification.cpu_millis < 1
            or claim.specification.memory_bytes < 1
        ):
            raise ProviderFailure("resource_limits_invalid", False)
        credentials = claim.credentials
        if credentials is None:
            raise ProviderFailure("credentials_invalid", False)
        if not credentials.user or not credentials.database or not credentials.password:
            raise ProviderFailure("credentials_invalid", False)
        if not credentials.administrator_password:
            raise ProviderFailure("credentials_invalid", False)

    def _resolve_image(self) -> Image:
        try:
            return self._client.images.get(self._approved_image)
        except ImageNotFound:
            return self._client.images.pull(self._approved_image)

    def _local_image(self) -> Image:
        try:
            return self._client.images.get(self._approved_image)
        except ImageNotFound:
            raise ProviderFailure("provider_drift", False) from None

    def _container(self, name: str) -> Container | None:
        try:
            return self._client.containers.get(name)
        except NotFound:
            return None

    def _volume(self, name: str) -> Volume | None:
        try:
            return self._client.volumes.get(name)
        except NotFound:
            return None

    def _ensure_volume(self, name: str, labels: dict[str, str]) -> Volume:
        volume = self._volume(name)
        if volume is None:
            volume = self._client.volumes.create(name=name, labels=labels)
        self._require_labels(volume, labels)
        return volume

    def _required_volume(self, name: str, labels: dict[str, str]) -> Volume:
        volume = self._volume(name)
        if volume is None:
            raise ProviderFailure("provider_drift", False)
        self._require_labels(volume, labels)
        return volume

    @staticmethod
    def _sql_init_script(user: str, database: str, password: str) -> bytes:
        role = sql.Identifier(user).as_string()
        db = sql.Identifier(database).as_string()
        literal = sql.Literal(password).as_string()
        statement = (
            f"CREATE ROLE {role} LOGIN PASSWORD {literal} NOSUPERUSER NOCREATEDB NOCREATEROLE;\n"
            f"CREATE DATABASE {db} OWNER {role};\n"
            "REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;\n"
            "REVOKE CONNECT ON DATABASE template1 FROM PUBLIC;\n"
            f"REVOKE CONNECT ON DATABASE {db} FROM PUBLIC;\n"
            f"GRANT CONNECT ON DATABASE {db} TO {role};\n"
        )
        return statement.encode("utf-8")

    @staticmethod
    def _configuration_archive(claim: DatabaseExecutionClaim) -> bytes:
        credentials = claim.credentials
        if credentials is None:
            raise ProviderFailure("credentials_invalid", False)
        contents = (
            (_INIT_PASSWORD_FILE, credentials.administrator_password.encode("utf-8")),
            (
                _INIT_SQL_FILE,
                DockerPostgresProvider._sql_init_script(
                    credentials.user, credentials.database, credentials.password
                ),
            ),
        )
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w") as archive:
            for name, data in contents:
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                entry.mode = 0o600
                entry.uid = 999
                entry.gid = 999
                entry.uname = ""
                entry.gname = ""
                archive.addfile(entry, io.BytesIO(data))
        return output.getvalue()

    def _run_helper(
        self,
        *,
        claim: DatabaseExecutionClaim,
        image_id: str,
        config_volume: str,
        labels: dict[str, str],
        seed: bool,
    ) -> None:
        helper_name = f"{self._root_name(claim)}-init"
        previous = self._container(helper_name)
        if previous is not None:
            self._verify_helper(previous, claim, image_id, config_volume, labels)
            previous.remove(force=True)

        helper = self._client.containers.run(
            image_id,
            command=["sleep", "60"],
            name=helper_name,
            user="0:0",
            detach=True,
            labels=labels,
            volumes={config_volume: {"bind": "/config", "mode": "rw"}},
            network_mode="none",
            tmpfs={"/var/lib/postgresql/data": "rw,noexec,nosuid,size=1m"},
            auto_remove=False,
        )
        self._verify_helper(helper, claim, image_id, config_volume, labels)
        try:
            if seed:
                accepted = helper.put_archive("/config", self._configuration_archive(claim))
                if not accepted:
                    raise ProviderFailure("configuration_write_failed", True)
            else:
                result = helper.exec_run(["rm", "-f", f"/config/{_INIT_SQL_FILE}"])
                if result.exit_code != 0:
                    raise ProviderFailure("configuration_cleanup_failed", True)
        finally:
            helper.remove(force=True)

    def _verify_helper(
        self,
        helper: Container,
        claim: DatabaseExecutionClaim,
        image_id: str,
        config_volume: str,
        labels: dict[str, str],
    ) -> None:
        self._require_labels(helper, labels)
        helper.reload()
        attrs = helper.attrs
        if attrs.get("Image") != image_id:
            raise ProviderFailure("provider_drift", False)
        config = attrs.get("Config", {})
        host = attrs.get("HostConfig", {})
        mounts = {
            mount.get("Destination"): mount
            for mount in attrs.get("Mounts", [])
            if not (
                mount.get("Type") == "tmpfs"
                and mount.get("Destination") == "/var/lib/postgresql/data"
            )
        }
        mount = mounts.get("/config")
        if (
            config.get("User") != "0:0"
            or config.get("Cmd") != ["sleep", "60"]
            or host.get("NetworkMode") != "none"
            or bool(host.get("PortBindings"))
            or host.get("AutoRemove") is not False
            or len(mounts) != 1
            or mount is None
            or mount.get("Type") != "volume"
            or mount.get("Name") != config_volume
            or mount.get("RW") is not True
        ):
            raise ProviderFailure("provider_drift", False)

    def _port(self, container: Container) -> int:
        ports = container.attrs.get("NetworkSettings", {}).get("Ports") or {}
        bindings = ports.get(_POSTGRES_PORT) or []
        if len(bindings) != 1:
            raise ProviderFailure("provider_drift", False)
        binding = bindings[0]
        if binding.get("HostIp") != self._bind_host:
            raise ProviderFailure("provider_drift", False)
        try:
            port = int(binding.get("HostPort", ""))
        except (TypeError, ValueError):
            raise ProviderFailure("provider_drift", False) from None
        if not 1 <= port <= 65535:
            raise ProviderFailure("provider_drift", False)
        return port

    def _verify_container(
        self,
        container: Container,
        claim: DatabaseExecutionClaim,
        labels: dict[str, str],
        image_id: str,
        data_volume: str,
        config_volume: str,
        *,
        allow_legacy_network: bool = False,
        verify_port: bool = True,
    ) -> int:
        self._require_labels(container, labels)
        container.reload()
        attrs = container.attrs
        if attrs.get("Image") != image_id:
            raise ProviderFailure("provider_drift", False)
        host = attrs.get("HostConfig", {})
        network_name = self._resource_network_name(claim)
        networks = attrs.get("NetworkSettings", {}).get("Networks") or {}
        if host.get("NetworkMode") == "none":
            if not allow_legacy_network or set(networks) not in (set(), {"none"}):
                raise ProviderFailure("provider_drift", False)
        else:
            if host.get("NetworkMode") != network_name or network_name not in networks:
                raise ProviderFailure("provider_drift", False)
            self._require_resource_network(claim, allow_legacy=allow_legacy_network)
            for attached_network_name in networks:
                if attached_network_name == network_name:
                    continue
                self._require_deployment_network(claim, attached_network_name)
        config = attrs.get("Config", {})
        if host.get("NanoCpus") != claim.specification.cpu_millis * 1_000_000:
            raise ProviderFailure("provider_drift", False)
        if host.get("Memory") != claim.specification.memory_bytes:
            raise ProviderFailure("provider_drift", False)
        if (host.get("RestartPolicy") or {}).get("Name") != "unless-stopped":
            raise ProviderFailure("provider_drift", False)
        bindings = host.get("PortBindings") or {}
        postgres_bindings = bindings.get(_POSTGRES_PORT) or []
        if (
            set(bindings) != {_POSTGRES_PORT}
            or len(postgres_bindings) != 1
            or postgres_bindings[0].get("HostIp") != self._bind_host
        ):
            raise ProviderFailure("provider_drift", False)
        env = set(config.get("Env") or [])
        if "POSTGRES_PASSWORD_FILE=/docker-entrypoint-initdb.d/admin_password" not in env:
            raise ProviderFailure("provider_drift", False)
        if "POSTGRES_HOST_AUTH_METHOD=scram-sha-256" not in env:
            raise ProviderFailure("provider_drift", False)
        if any(item.startswith("POSTGRES_PASSWORD=") for item in env):
            raise ProviderFailure("provider_drift", False)
        if config.get("User", "") != "":
            raise ProviderFailure("provider_drift", False)

        mounts = {mount.get("Destination"): mount for mount in attrs.get("Mounts", [])}
        data_mount = mounts.get("/var/lib/postgresql/data")
        config_mount = mounts.get("/docker-entrypoint-initdb.d")
        if (
            data_mount is None
            or data_mount.get("Type") != "volume"
            or data_mount.get("Name") != data_volume
            or data_mount.get("RW") is not True
            or config_mount is None
            or config_mount.get("Type") != "volume"
            or config_mount.get("Name") != config_volume
            or config_mount.get("RW") is not False
            or len(mounts) != 2
        ):
            raise ProviderFailure("provider_drift", False)
        return self._port(container) if verify_port else 0

    def _require_deployment_network(self, claim: DatabaseExecutionClaim, network_name: str) -> None:
        try:
            network = self._client.networks.get(network_name)
        except NotFound:
            raise ProviderFailure("provider_drift", False) from None
        network.reload()
        attributes = network.attrs or {}
        labels = attributes.get("Labels") or {}
        if (
            attributes.get("Internal") is not True
            or labels.get("devhub.managed") != "application-deployment"
            or labels.get("devhub.network") != network_name
            or labels.get("devhub.target") != claim.target_id
            or not re.fullmatch(r"devhub-deploy-[0-9a-f]{32}-[1-9][0-9]*", network_name)
        ):
            raise ProviderFailure("provider_drift", False)

    def _seed_and_start(
        self,
        claim: DatabaseExecutionClaim,
        image: Image,
        labels: dict[str, str],
        data_name: str,
        config_name: str,
    ) -> Container:
        existing_data = self._volume(data_name)
        existing_config = self._volume(config_name)
        if existing_data is not None:
            self._require_labels(existing_data, labels)
        if existing_config is not None:
            self._require_labels(existing_config, labels)
        if existing_data is not None:
            if self._data_directory_initialized(claim, image.id, data_name, labels):
                raise ProviderFailure("provider_drift", False)
        self._ensure_volume(data_name, labels)
        self._ensure_volume(config_name, labels)
        self._run_helper(
            claim=claim, image_id=image.id, config_volume=config_name, labels=labels, seed=True
        )
        return self._start_container(claim, image, labels, data_name, config_name)

    def _start_existing_data(
        self,
        claim: DatabaseExecutionClaim,
        image: Image,
        labels: dict[str, str],
        data_name: str,
        config_name: str,
    ) -> Container:
        self._required_volume(data_name, labels)
        self._required_volume(config_name, labels)
        if not self._data_directory_initialized(claim, image.id, data_name, labels):
            raise ProviderFailure("provider_drift", False)
        self._run_helper(
            claim=claim, image_id=image.id, config_volume=config_name, labels=labels, seed=False
        )
        return self._start_container(claim, image, labels, data_name, config_name)

    def _start_container(
        self,
        claim: DatabaseExecutionClaim,
        image: Image,
        labels: dict[str, str],
        data_name: str,
        config_name: str,
    ) -> Container:
        container = self._client.containers.run(
            image.id,
            name=self._root_name(claim),
            detach=True,
            labels=labels,
            network=self._resource_network_name(claim),
            environment={
                "POSTGRES_PASSWORD_FILE": "/docker-entrypoint-initdb.d/admin_password",
                "POSTGRES_HOST_AUTH_METHOD": "scram-sha-256",
            },
            ports={_POSTGRES_PORT: (self._bind_host, None)},
            volumes={
                data_name: {"bind": "/var/lib/postgresql/data", "mode": "rw"},
                config_name: {"bind": "/docker-entrypoint-initdb.d", "mode": "ro"},
            },
            nano_cpus=claim.specification.cpu_millis * 1_000_000,
            mem_limit=claim.specification.memory_bytes,
            restart_policy={"Name": "unless-stopped"},
            auto_remove=False,
        )
        return container

    def _data_directory_initialized(
        self,
        claim: DatabaseExecutionClaim,
        image_id: str,
        data_volume: str,
        labels: dict[str, str],
    ) -> bool:
        helper_name = f"{self._root_name(claim)}-init"
        previous = self._container(helper_name)
        if previous is not None:
            self._require_labels(previous, labels)
            try:
                self._verify_helper(
                    previous, claim, image_id, f"{self._root_name(claim)}-config", labels
                )
            except ProviderFailure:
                self._verify_data_probe_helper(previous, image_id, data_volume, labels)
            previous.remove(force=True)
        helper = self._client.containers.run(
            image_id,
            command=["sleep", "60"],
            name=helper_name,
            user="0:0",
            detach=True,
            labels=labels,
            volumes={data_volume: {"bind": "/data", "mode": "ro"}},
            network_mode="none",
            tmpfs={"/var/lib/postgresql/data": "rw,noexec,nosuid,size=1m"},
            auto_remove=False,
        )
        self._verify_data_probe_helper(helper, image_id, data_volume, labels)
        try:
            result = helper.exec_run(["test", "-f", "/data/PG_VERSION"])
            if result.exit_code not in (0, 1):
                raise ProviderFailure("provider_unavailable", True)
            exit_code: int = int(result.exit_code)
            return exit_code == 0
        finally:
            helper.remove(force=True)

    def _verify_data_probe_helper(
        self,
        helper: Container,
        image_id: str,
        data_volume: str,
        labels: dict[str, str],
    ) -> None:
        self._require_labels(helper, labels)
        helper.reload()
        attrs = helper.attrs
        mounts = {
            mount.get("Destination"): mount
            for mount in attrs.get("Mounts", [])
            if not (
                mount.get("Type") == "tmpfs"
                and mount.get("Destination") == "/var/lib/postgresql/data"
            )
        }
        mount = mounts.get("/data")
        if (
            attrs.get("Image") != image_id
            or attrs.get("Config", {}).get("User") != "0:0"
            or attrs.get("Config", {}).get("Cmd") != ["sleep", "60"]
            or attrs.get("HostConfig", {}).get("NetworkMode") != "none"
            or bool(attrs.get("HostConfig", {}).get("PortBindings"))
            or attrs.get("HostConfig", {}).get("AutoRemove") is not False
            or mount is None
            or mount.get("Type") != "volume"
            or mount.get("Name") != data_volume
            or mount.get("RW") is not False
            or len(mounts) != 1
        ):
            raise ProviderFailure("provider_drift", False)

    @staticmethod
    def _ready(container: Container, claim: DatabaseExecutionClaim) -> bool:
        credentials = claim.credentials
        if credentials is None:
            raise ProviderFailure("credentials_invalid", False)
        result = container.exec_run(
            [
                "psql",
                "-h",
                "127.0.0.1",
                "-U",
                credentials.user,
                "-d",
                credentials.database,
                "-tAc",
                "SELECT 1",
            ],
            environment={"PGPASSWORD": credentials.password},
        )
        return result.exit_code == 0 and bytes(result.output).strip() == b"1"

    def _wait_until_ready(self, container: Container, claim: DatabaseExecutionClaim) -> None:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            container.reload()
            if container.status == "dead":
                raise ProviderFailure("provider_drift", False)
            if container.status == "running":
                try:
                    if self._ready(container, claim):
                        return
                except ProviderFailure:
                    raise
                except Exception:
                    # Startup/authentication errors are retried only until the
                    # fixed readiness deadline; raw command output is discarded.
                    pass
            time.sleep(0.25)
        raise ProviderFailure("readiness_timeout", True)

    def _provision(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint:
        self._validate_claim(claim)
        labels = self._labels(claim)
        root = self._root_name(claim)
        data_name = f"{root}-data"
        config_name = f"{root}-config"
        image = self._resolve_image()
        self._migrate_legacy_resource_network(claim, image.id, labels, data_name, config_name)
        self._ensure_resource_network(claim)
        container = self._container(root)
        if container is None:
            marker = self._network_migration_marker(claim)
            if marker is None:
                container = self._seed_and_start(claim, image, labels, data_name, config_name)
            else:
                container = self._start_existing_data(claim, image, labels, data_name, config_name)
        else:
            self._required_volume(data_name, labels)
            self._required_volume(config_name, labels)
            self._verify_container(
                container,
                claim,
                labels,
                image.id,
                data_name,
                config_name,
                allow_legacy_network=True,
            )
            container.reload()
            if container.status == "dead":
                raise ProviderFailure("provider_drift", False)
            if container.attrs.get("HostConfig", {}).get("NetworkMode") == "none":
                self._ensure_network_migration_marker(claim)
                container.remove(force=True)
                container = self._start_existing_data(claim, image, labels, data_name, config_name)
            elif container.status == "paused":
                container.unpause()
            elif container.status != "running":
                container.start()

        port = self._verify_container(container, claim, labels, image.id, data_name, config_name)
        self._wait_until_ready(container, claim)
        self._run_helper(
            claim=claim, image_id=image.id, config_volume=config_name, labels=labels, seed=False
        )
        marker = self._network_migration_marker(claim)
        if marker is not None:
            self._remove_if_present(marker, force=True)
        return ResourceProviderEndpoint(self._advertised_host, port, provider_id=root)

    def _inspect(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint | None:
        self._validate_claim(claim)
        labels = self._labels(claim)
        root = self._root_name(claim)
        container = self._container(root)
        if container is None:
            return None
        self._require_resource_network(claim)
        data_name = f"{root}-data"
        config_name = f"{root}-config"
        self._required_volume(data_name, labels)
        self._required_volume(config_name, labels)
        image = self._local_image()
        port = self._verify_container(container, claim, labels, image.id, data_name, config_name)
        if container.status != "running":
            return None
        try:
            if not self._ready(container, claim):
                return None
        except ProviderFailure:
            raise
        except Exception:
            raise ProviderFailure("provider_unavailable", True) from None
        return ResourceProviderEndpoint(self._advertised_host, port, provider_id=root)

    def _delete(self, claim: DatabaseExecutionClaim) -> DeletionObservation:
        root = self._root_name(claim)
        objects: list[tuple[str, Any]] = []
        for name in (root, f"{root}-init"):
            item = self._container(name)
            if item is not None:
                self._require_delete_labels(item, claim)
                objects.append(("container", item))
        for name in (f"{root}-data", f"{root}-config"):
            item = self._volume(name)
            if item is not None:
                self._require_delete_labels(item, claim)
                objects.append(("volume", item))
        marker = self._network_migration_marker(claim, allow_previous_generation=True)
        if marker is not None:
            objects.append(("volume", marker))
        network_name = self._resource_network_name(claim)
        try:
            network = self._client.networks.get(network_name)
        except NotFound:
            network = None
        if network is not None:
            self._require_delete_labels(network, claim)
            network.reload()
            attributes = network.attrs or {}
            if not self._resource_network_is_owned(attributes, claim) or not (
                self._resource_network_egress_is_blocked(attributes)
                or self._resource_network_is_legacy_internal(attributes)
            ):
                raise ProviderFailure("ownership_conflict", False)
            objects.append(("network", network))

        observed = bool(objects)
        # Verify every object's ownership before making any deletion, so a name
        # collision never causes partial cleanup of somebody else's data.
        for kind, item in objects:
            if kind == "container":
                self._remove_if_present(item, force=True)
        for kind, item in objects:
            if kind == "network":
                try:
                    item.remove()
                except NotFound:
                    pass
        for kind, item in objects:
            if kind == "volume":
                self._remove_if_present(item, force=True)
        return DeletionObservation(absent=True, observed_owned_object=observed)

    @staticmethod
    def _remove_if_present(item: Any, *, force: bool) -> None:
        try:
            item.remove(force=force)
        except NotFound:
            # A concurrent retry has already removed this exact object.
            return

    @classmethod
    def _require_delete_labels(cls, item: Any, claim: DatabaseExecutionClaim) -> None:
        labels = cls._object_labels(item)
        if (
            labels.get(_MANAGED) != "true"
            or labels.get(_INSTALLATION) != str(claim.installation_id)
            or labels.get(_RESOURCE) != str(claim.resource_id)
        ):
            raise ProviderFailure("ownership_conflict", False)
        try:
            generation = int(labels.get(_GENERATION, ""))
        except ValueError:
            raise ProviderFailure("ownership_conflict", False) from None
        if generation < 1 or generation > claim.generation:
            raise ProviderFailure("ownership_conflict", False)

    @staticmethod
    def _discovered_resource(item: Any, installation_id: UUID) -> UUID | None:
        labels = DockerPostgresProvider._object_labels(item)
        if labels.get(_MANAGED) != "true" or labels.get(_INSTALLATION) != str(installation_id):
            return None
        try:
            generation = int(labels[_GENERATION])
            resource_id = UUID(labels[_RESOURCE])
        except (KeyError, ValueError, TypeError):
            return None
        return resource_id if generation > 0 else None

    def _discover(self, installation_id: UUID) -> tuple[UUID, ...]:
        label = f"{_INSTALLATION}={installation_id}"
        found: set[UUID] = set()
        containers = self._client.containers.list(all=True, filters={"label": label})
        volumes = self._client.volumes.list(filters={"label": label})
        networks = self._client.networks.list(filters={"label": label})
        for item in (*containers, *volumes, *networks):
            resource_id = self._discovered_resource(item, installation_id)
            if resource_id is not None:
                found.add(resource_id)
        return tuple(sorted(found, key=str))
