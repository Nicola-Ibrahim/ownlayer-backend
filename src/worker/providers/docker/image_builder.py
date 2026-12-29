"""Build source on a dedicated mutual-TLS Docker host and publish an OCI image."""

from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import logging
import os
import re
import stat
import tarfile
import tempfile
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

import docker  # type: ignore[import-untyped]
from docker import auth as docker_auth
from docker.tls import TLSConfig  # type: ignore[import-untyped]

from hub.domain.delivery.image_build import ImageBuild
from worker.jobs.builds.contracts import (
    ImageBuildCancellation,
    ImageBuilder,
    ImageBuildExecutionCancelled,
    ImageBuildExecutionOutput,
    ImageBuildFailure,
    PublishedImage,
)
from worker.providers.docker.registry_auth import (
    RegistryAuthenticationError,
    RegistryAuthenticator,
)

_REGISTRY_HOST = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)"
    r"(?:\.(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?))*(?::([1-9][0-9]{0,4}))?\Z"
)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
_MAX_EXPANDED_BYTES = 200 * 1024 * 1024
_MAX_FILES = 20_000
_MAX_LOG_BYTES = 65_536
_ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_LOGGER = logging.getLogger(__name__)


def _append_log(log: bytearray, value: str) -> None:
    if len(value) > _MAX_LOG_BYTES * 2:
        value = value[-(_MAX_LOG_BYTES * 2) :]
    normalized = _ANSI_ESCAPE.sub("", value)
    normalized = "".join(
        character
        for character in normalized
        if character in "\n\r\t" or ord(character) >= 32 and ord(character) != 127
    )
    log.extend(normalized.encode("utf-8", errors="replace"))
    if len(log) > _MAX_LOG_BYTES:
        del log[:-_MAX_LOG_BYTES]


def _log_content(log: bytearray) -> str:
    return bytes(log).decode("utf-8", errors="ignore")


def _safe_build_context(source_archive: bytes, build: ImageBuild) -> tuple[bytes, str]:
    if not isinstance(source_archive, bytes) or not 1 <= len(source_archive) <= _MAX_ARCHIVE_BYTES:
        raise ImageBuildFailure("source_archive_invalid", retryable=False)
    try:
        with ZipFile(io.BytesIO(source_archive)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > _MAX_FILES:
                raise ImageBuildFailure("source_archive_invalid", retryable=False)
            root: str | None = None
            path_types: dict[str, int] = {}
            expanded = 0
            actual_expanded = 0
            files: list[tuple[str, bytes, int]] = []
            for entry in entries:
                name = entry.filename
                if (
                    not name
                    or "\\" in name
                    or "\x00" in name
                    or ":" in name
                    or name.startswith("/")
                    or any(ord(char) < 32 or ord(char) == 127 for char in name)
                ):
                    raise ImageBuildFailure("source_archive_invalid", retryable=False)
                parts = (name[:-1] if entry.is_dir() else name).split("/")
                if (
                    not parts
                    or any(part in {"", ".", ".."} for part in parts)
                    or (root is not None and parts[0] != root)
                ):
                    raise ImageBuildFailure("source_archive_invalid", retryable=False)
                root = parts[0]
                mode = entry.external_attr >> 16
                file_type = stat.S_IFMT(mode)
                if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
                    raise ImageBuildFailure("source_archive_invalid", retryable=False)
                canonical_path = "/".join(parts)
                is_directory = entry.is_dir() or file_type == stat.S_IFDIR
                if canonical_path in path_types or any(
                    path_types.get("/".join(parts[:index])) == stat.S_IFREG
                    for index in range(1, len(parts))
                ):
                    raise ImageBuildFailure("source_archive_invalid", retryable=False)
                if not is_directory and any(
                    path.startswith(canonical_path + "/") for path in path_types
                ):
                    raise ImageBuildFailure("source_archive_invalid", retryable=False)
                path_types[canonical_path] = stat.S_IFDIR if is_directory else stat.S_IFREG
                if is_directory:
                    continue
                expanded += entry.file_size
                if entry.file_size < 0 or expanded > _MAX_EXPANDED_BYTES:
                    raise ImageBuildFailure("source_archive_too_large", retryable=False)
                relative_to_root = "/".join(parts[1:])
                context_prefix = "" if build.build_context == "." else build.build_context + "/"
                if not relative_to_root.startswith(context_prefix):
                    continue
                context_path = relative_to_root[len(context_prefix) :]
                if not context_path:
                    continue
                content = bytearray()
                with archive.open(entry) as source_file:
                    while chunk := source_file.read(64 * 1024):
                        actual_expanded += len(chunk)
                        if (
                            len(content) + len(chunk) > entry.file_size
                            or actual_expanded > _MAX_EXPANDED_BYTES
                        ):
                            raise ImageBuildFailure("source_archive_too_large", retryable=False)
                        content.extend(chunk)
                if len(content) != entry.file_size:
                    raise ImageBuildFailure("source_archive_invalid", retryable=False)
                permissions = 0o755 if mode & 0o111 else 0o644
                files.append((context_path, bytes(content), permissions))

            if root is None:
                raise ImageBuildFailure("source_archive_invalid", retryable=False)
            dockerfile_path = (
                build.dockerfile_path
                if build.build_context == "."
                else build.dockerfile_path.removeprefix(build.build_context + "/")
            )
            if not any(path == dockerfile_path for path, _, _ in files):
                raise ImageBuildFailure("build_dockerfile_missing", retryable=False)
            output = io.BytesIO()
            with tarfile.open(fileobj=output, mode="w", format=tarfile.PAX_FORMAT) as context:
                for path, file_content, permissions in sorted(files):
                    info = tarfile.TarInfo(path)
                    info.size = len(file_content)
                    info.mode = permissions
                    info.mtime = 0
                    context.addfile(info, io.BytesIO(file_content))
            return output.getvalue(), dockerfile_path
    except ImageBuildFailure:
        raise
    except (BadZipFile, EOFError, OSError, RuntimeError, ValueError) as error:
        raise ImageBuildFailure("source_archive_invalid", retryable=False) from error


class DockerImageBuilder(ImageBuilder):
    """Run BuildKit builds on a dedicated remote Docker host, never on the control plane."""

    def __init__(
        self,
        *,
        docker_url: str,
        tls_ca_pem: str,
        tls_certificate_pem: str,
        tls_private_key_pem: str,
        registry: str,
        registry_authenticator: RegistryAuthenticator,
        max_cpu_millis: int,
        max_memory_bytes: int,
    ) -> None:
        parsed = urlsplit(docker_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Image builder must use a verified remote HTTPS Docker endpoint")
        assert parsed.hostname is not None
        if parsed.hostname.casefold() == "localhost" or parsed.hostname.casefold().endswith(
            ".localhost"
        ):
            raise ValueError("Image builder must use a remote Docker host")
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address is not None and (
            not address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
            or address.is_reserved
        ):
            raise ValueError("Image builder IP address must be private and routable")
        registry_match = _REGISTRY_HOST.fullmatch(registry)
        if not registry_match or len(registry) > 255:
            raise ValueError("OCI registry host is invalid")
        if registry_match.group(1) is not None and int(registry_match.group(1)) > 65535:
            raise ValueError("OCI registry port is invalid")
        if not all(
            callable(getattr(registry_authenticator, method, None))
            for method in ("credentials", "close")
        ):
            raise ValueError("OCI registry authenticator is required")
        if max_cpu_millis < 1 or max_memory_bytes < 1:
            raise ValueError("Image build capacity must be positive")
        self._registry = registry
        self._registry_authenticator = registry_authenticator
        self._max_cpu_millis = max_cpu_millis
        self._max_memory_bytes = max_memory_bytes
        self._tls_directory = tempfile.TemporaryDirectory(prefix="devhub-build-tls-")
        try:
            ca_path = self._write_tls_file("ca.pem", tls_ca_pem)
            certificate_path = self._write_tls_file("client.pem", tls_certificate_pem)
            private_key_path = self._write_tls_file("client-key.pem", tls_private_key_pem)
            tls = TLSConfig(
                client_cert=(certificate_path, private_key_path),
                ca_cert=ca_path,
                verify=True,
            )
            self._client = docker.APIClient(base_url=docker_url, timeout=30, tls=tls)
        except Exception:
            self._tls_directory.cleanup()
            raise

    def _write_tls_file(self, name: str, value: str) -> str:
        if not value.strip():
            raise ValueError("Image builder mutual TLS material is incomplete")
        path = os.path.join(self._tls_directory.name, name)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(value)
        return path

    def _buildkit_stream(
        self,
        *,
        context: bytes,
        dockerfile: str,
        image_tag: str,
        platform: str,
        labels: dict[str, str],
        cancellation: ImageBuildCancellation,
    ) -> Iterator[dict[str, Any]]:
        """Call the Engine build endpoint with version=2 to require BuildKit."""
        if cancellation.cancelled:
            raise ImageBuildExecutionCancelled
        params = {
            "t": image_tag,
            "rm": True,
            "forcerm": True,
            "pull": True,
            "dockerfile": dockerfile,
            "memory": self._max_memory_bytes,
            "memswap": self._max_memory_bytes,
            "cpuperiod": 100_000,
            "cpuquota": self._max_cpu_millis * 100,
            "networkmode": "none",
            "platform": platform,
            "labels": json.dumps(labels, separators=(",", ":")),
            "version": "2",
        }
        headers = {"Content-Type": "application/tar"}
        self._client._set_auth_headers(headers)
        response = self._client._post(
            self._client._url("/build"),
            data=io.BytesIO(context),
            params=params,
            headers=headers,
            stream=True,
        )
        close_response = getattr(response, "close", None)
        if callable(close_response):
            cancellation.on_cancel(close_response)

        def stream() -> Iterator[dict[str, Any]]:
            try:
                yield from self._client._stream_helper(response, decode=True)
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()

        return stream()

    def _push_stream(
        self, *, repository: str, tag: str, cancellation: ImageBuildCancellation
    ) -> Iterator[dict[str, Any]]:
        """Stream the registry push so cancellation can close its active HTTP response."""
        if cancellation.cancelled:
            raise ImageBuildExecutionCancelled
        try:
            credentials = self._registry_authenticator.credentials()
        except RegistryAuthenticationError as error:
            raise ImageBuildFailure(error.code, retryable=True) from None
        response = self._client._post_json(
            self._client._url("/images/{0}/push", repository),
            None,
            headers={
                "X-Registry-Auth": docker_auth.encode_header(
                    {"username": credentials.username, "password": credentials.password}
                )
            },
            stream=True,
            params={"tag": tag},
        )
        self._client._raise_for_status(response)
        close_response = getattr(response, "close", None)
        if callable(close_response):
            cancellation.on_cancel(close_response)

        def stream() -> Iterator[dict[str, Any]]:
            try:
                yield from self._client._stream_helper(response, decode=True)
            finally:
                if callable(close_response):
                    close_response()

        return stream()

    async def build_and_publish(
        self, build: ImageBuild, source_archive: bytes, cancellation: ImageBuildCancellation
    ) -> ImageBuildExecutionOutput:
        task = asyncio.create_task(
            asyncio.to_thread(self._build_and_publish, build, source_archive, cancellation)
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancellation.cancel()
            # Interrupt active builder/push HTTP streams, but keep this task alive
            # until the SDK thread removes its temporary image and exits.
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

    def _build_and_publish(
        self,
        build: ImageBuild,
        source_archive: bytes,
        cancellation: ImageBuildCancellation | None = None,
    ) -> ImageBuildExecutionOutput:
        cancellation = cancellation or ImageBuildCancellation()
        if cancellation.cancelled:
            raise ImageBuildExecutionCancelled
        if not build.architecture.startswith("linux_"):
            raise ImageBuildFailure("build_architecture_unsupported", retryable=False)
        architecture = build.architecture.removeprefix("linux_")
        if architecture not in {"amd64", "arm64"}:
            raise ImageBuildFailure("build_architecture_unsupported", retryable=False)
        context, dockerfile = _safe_build_context(source_archive, build)
        repository = f"projects/{build.project_id.hex}/repositories/{build.repository_id.hex}"
        tag = f"build-{build.id.hex}-g{build.generation}"
        image = f"{self._registry}/{repository}"
        image_tag = f"{image}:{tag}"
        log = bytearray()
        try:
            output = self._buildkit_stream(
                context=context,
                dockerfile=dockerfile,
                image_tag=image_tag,
                platform=f"linux/{architecture}",
                cancellation=cancellation,
                labels={
                    "devhub.build": str(build.id),
                    "devhub.project": str(build.project_id),
                    "devhub.repository": str(build.repository_id),
                    "devhub.source_revision": build.source_revision.commit_sha,
                    "devhub.generation": str(build.generation),
                },
            )
            for event in output:
                if cancellation.cancelled:
                    raise ImageBuildExecutionCancelled
                stream = event.get("stream")
                if isinstance(stream, str):
                    _append_log(log, stream)
                if event.get("error"):
                    raise ImageBuildFailure(
                        "image_build_failed", retryable=False, log_content=_log_content(log)
                    )
            if cancellation.cancelled:
                raise ImageBuildExecutionCancelled
            digest: str | None = None
            push_output = self._push_stream(repository=image, tag=tag, cancellation=cancellation)
            for event in push_output:
                if cancellation.cancelled:
                    raise ImageBuildExecutionCancelled
                if event.get("error"):
                    raise ImageBuildFailure(
                        "artifact_publish_failed", retryable=True, log_content=_log_content(log)
                    )
                auxiliary = event.get("aux")
                if isinstance(auxiliary, dict) and isinstance(auxiliary.get("Digest"), str):
                    digest = auxiliary["Digest"]
            if digest is None or not _DIGEST.fullmatch(digest):
                raise ImageBuildFailure(
                    "artifact_digest_missing", retryable=True, log_content=_log_content(log)
                )
            return ImageBuildExecutionOutput(
                PublishedImage(self._registry, repository, digest), _log_content(log)
            )
        except ImageBuildFailure:
            raise
        except ImageBuildExecutionCancelled:
            raise
        except Exception as error:
            if cancellation.cancelled:
                raise ImageBuildExecutionCancelled from error
            # Docker responses may include source text, remote details or secret values.
            raise ImageBuildFailure(
                "image_build_provider_unavailable",
                retryable=True,
                log_content=_log_content(log),
            ) from error
        finally:
            try:
                self._client.remove_image(image_tag, force=False, noprune=False)
            except docker.errors.ImageNotFound:
                pass
            except Exception:
                _LOGGER.warning(
                    "Unable to remove temporary image from isolated build target",
                    extra={
                        "build_id": str(build.id),
                        "build_generation": build.generation,
                    },
                )

    def close(self) -> None:
        try:
            self._client.close()
        finally:
            try:
                self._registry_authenticator.close()
            finally:
                self._tls_directory.cleanup()
