import asyncio
import io
import tarfile
import threading
from datetime import UTC, datetime
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from ownlayer_contracts.delivery import ImageBuildExecutionContext
from worker.jobs.builds.contracts import (
    ImageBuildCancellation,
    ImageBuildExecutionCancelled,
    ImageBuildFailure,
    ImageBuildProviderInput,
)
from worker.providers.docker.image_builder import (
    DockerImageBuilder,
    _append_log,
    _log_content,
    _safe_build_context,
)
from worker.providers.docker.registry_auth import RegistryCredentials, StaticRegistryAuthenticator

NOW = datetime(2026, 12, 11, tzinfo=UTC)


def build() -> ImageBuild:
    target = InfrastructureTarget(
        id="isolated-builder",
        name="Isolated builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="BACKEND_BUILD_DOCKER_URL",
        capacity=Capacity(5, 8000, 8_000_000_000, 50_000_000_000),
    )
    return ImageBuild.accept(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        target=target,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        dockerfile_path="app/Dockerfile",
        build_context="app",
        now=NOW,
    )


def source_archive() -> bytes:
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("repo-root/README.md", "outside-context")
        archive.writestr("repo-root/app/Dockerfile", "FROM scratch\n")
        archive.writestr("repo-root/app/main.py", "print('hello')\n")
    return output.getvalue()


def provider_input(value: ImageBuild) -> ImageBuildProviderInput:
    context = ImageBuildExecutionContext(
        build_id=value.id,
        project_id=value.project_id,
        repository_id=value.repository_id,
        generation=value.generation,
        version=value.version,
        attempt=value.attempts,
        source_commit_sha=value.source_revision.commit_sha,
        configuration_digest=value.configuration_digest,
        architecture=value.architecture,
        dockerfile_path=value.dockerfile_path,
        build_context=value.build_context,
        target_id=value.target_id,
        execution_strategy=value.execution_strategy.value,
    )
    return ImageBuildProviderInput.from_context(context)


def test_source_archive_is_reduced_to_the_selected_safe_context() -> None:
    context, dockerfile = _safe_build_context(source_archive(), provider_input(build()))

    with tarfile.open(fileobj=io.BytesIO(context), mode="r:") as archive:
        assert sorted(archive.getnames()) == ["Dockerfile", "main.py"]
        assert archive.extractfile("Dockerfile").read() == b"FROM scratch\n"
    assert dockerfile == "Dockerfile"


def test_build_log_output_is_bounded_and_control_sequences_are_removed() -> None:
    log = bytearray()
    _append_log(log, "\x1b[31munsafe text\x1b[0m\x00\n")
    _append_log(log, "x" * 70_000)

    assert len(log) == 65_536
    assert b"\x1b" not in log
    assert b"\x00" not in log
    assert log.endswith(b"x" * 65_536)

    utf8_log = bytearray()
    _append_log(utf8_log, "€" * 30_000)
    assert len(_log_content(utf8_log).encode("utf-8")) <= 65_536


@pytest.mark.parametrize(
    "entries",
    [
        [("root/app/Dockerfile", "FROM scratch"), ("root/app/../secret", "secret")],
        [("root/app/Dockerfile", "FROM scratch"), ("root//app/main.py", "bad")],
        [
            ("root/app/Dockerfile", "FROM scratch"),
            ("root/app/main.py", "first"),
            ("root/app/main.py", "duplicate"),
        ],
        [
            ("root/app", "file"),
            ("root/app/Dockerfile", "FROM scratch"),
        ],
    ],
)
def test_source_archive_rejects_traversal_and_conflicting_paths(entries) -> None:
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for path, content in entries:
            archive.writestr(path, content)

    with pytest.raises(ImageBuildFailure) as error:
        _safe_build_context(output.getvalue(), provider_input(build()))

    assert error.value.code == "source_archive_invalid"


class DockerApiFake:
    def __init__(self) -> None:
        self.build_arguments: dict[str, object] | None = None
        self.push_arguments: dict[str, object] | None = None
        self.push_events = ({"aux": {"Digest": "sha256:" + "c" * 64}},)
        self.removed_images: list[tuple[str, bool, bool]] = []

    def _url(self, path, *arguments):
        return f"https://builder.example{path.format(*arguments)}"

    def _set_auth_headers(self, headers):
        self.auth_headers = headers.copy()

    def _post(self, url, **arguments):
        self.build_arguments = {"url": url, **arguments}
        return "build response"

    def _stream_helper(self, response, *, decode):
        assert decode is True
        if response == "build response":
            return iter(({"stream": "build output"},))
        assert response == "push response"
        return iter(self.push_events)

    def _post_json(self, url, data, **arguments):
        assert data is None
        self.push_arguments = {"url": url, **arguments}
        return "push response"

    def _raise_for_status(self, _response):
        return None

    def remove_image(self, image, *, force, noprune):
        self.removed_images.append((image, force, noprune))

    def push(self, **arguments):
        # Kept to ensure the adapter uses the cancellable raw response path.
        self.push_arguments = arguments
        return iter(({"stream": "build output"},))


def image_builder(client: DockerApiFake, authenticator=None) -> DockerImageBuilder:
    builder = DockerImageBuilder.__new__(DockerImageBuilder)
    builder._client = client
    builder._registry = "ghcr.io"
    builder._registry_authenticator = authenticator or StaticRegistryAuthenticator(
        "publisher", "secret"
    )
    builder._max_cpu_millis = 8000
    builder._max_memory_bytes = 8_000_000_000
    return builder


def test_image_build_disables_build_network_and_passes_registry_auth_only_to_push() -> None:
    client = DockerApiFake()
    accepted = provider_input(build())
    result = image_builder(client)._build_and_publish(accepted, source_archive())

    assert result.image.registry == "ghcr.io"
    assert result.image.image_repository.startswith("projects/")
    assert result.image.digest == "sha256:" + "c" * 64
    assert result.log_content == "build output"
    assert client.build_arguments is not None
    assert client.build_arguments["url"] == "https://builder.example/build"
    assert client.build_arguments["params"]["version"] == "2"
    assert client.build_arguments["params"]["networkmode"] == "none"
    assert client.build_arguments["params"]["pull"] is True
    assert client.build_arguments["params"]["memory"] == 8_000_000_000
    assert client.build_arguments["params"]["memswap"] == 8_000_000_000
    assert client.build_arguments["params"]["cpuperiod"] == 100_000
    assert client.build_arguments["params"]["cpuquota"] == 800_000
    assert client.build_arguments["headers"] == {"Content-Type": "application/tar"}
    assert "username" not in client.build_arguments["headers"]
    assert "password" not in client.build_arguments["headers"]
    assert client.build_arguments["stream"] is True
    assert client.push_arguments is not None
    assert client.push_arguments["headers"]["X-Registry-Auth"]
    assert b"publisher" not in client.push_arguments["headers"]["X-Registry-Auth"]
    assert b"secret" not in client.push_arguments["headers"]["X-Registry-Auth"]
    assert client.removed_images == [
        (
            "ghcr.io/projects/"
            f"{accepted.project_id.hex}/repositories/{accepted.repository_id.hex}:"
            f"build-{accepted.id.hex}-g{accepted.generation}",
            False,
            False,
        )
    ]


def test_image_builder_resolves_fresh_registry_credentials_for_each_push() -> None:
    class RefreshingAuthenticator:
        calls = 0

        def credentials(self) -> RegistryCredentials:
            self.calls += 1
            return RegistryCredentials("AWS", f"ecr-token-{self.calls}")

        def close(self) -> None:
            return

    client = DockerApiFake()
    authenticator = RefreshingAuthenticator()
    builder = image_builder(client, authenticator)

    builder._build_and_publish(provider_input(build()), source_archive())
    first_header = client.push_arguments["headers"]["X-Registry-Auth"]
    builder._build_and_publish(provider_input(build()), source_archive())
    second_header = client.push_arguments["headers"]["X-Registry-Auth"]

    assert authenticator.calls == 2
    assert first_header != second_header


def test_image_build_fails_closed_when_builder_does_not_return_an_immutable_digest() -> None:
    client = DockerApiFake()
    client.push_events = ({"status": "pushed"},)

    with pytest.raises(ImageBuildFailure) as error:
        image_builder(client)._build_and_publish(provider_input(build()), source_archive())

    assert error.value.code == "artifact_digest_missing"
    assert error.value.retryable is True
    assert error.value.log_content == "build output"
    assert len(client.removed_images) == 1


def test_image_cleanup_failure_does_not_change_success_or_log_provider_details(caplog) -> None:
    client = DockerApiFake()

    def fail_cleanup(*_args, **_kwargs):
        raise RuntimeError("registry credential must stay private")

    client.remove_image = fail_cleanup  # type: ignore[method-assign]
    result = image_builder(client)._build_and_publish(provider_input(build()), source_archive())

    assert result.image.digest == "sha256:" + "c" * 64
    assert "Unable to remove temporary image" in caplog.text
    assert "registry credential" not in caplog.text


def test_build_cancellation_closes_the_active_docker_http_response() -> None:
    class Response:
        closed = False

        def close(self):
            self.closed = True

    response = Response()
    client = DockerApiFake()
    client._post = lambda *_args, **_kwargs: response  # type: ignore[method-assign]
    cancellation = ImageBuildCancellation()
    image_builder(client)._buildkit_stream(
        context=b"context",
        dockerfile="Dockerfile",
        image_tag="ghcr.io/project:tag",
        platform="linux/amd64",
        labels={},
        cancellation=cancellation,
    )

    cancellation.cancel()
    assert response.closed is True


def test_task_cancellation_closes_active_build_response_and_drains_builder_thread() -> None:
    async def scenario() -> None:
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        class Response:
            closed = False

            def close(self):
                self.closed = True

        response = Response()
        builder = image_builder(DockerApiFake())

        def execute(_build, _archive, cancellation):
            cancellation.on_cancel(response.close)
            started.set()
            try:
                release.wait(timeout=3)
                if cancellation.cancelled:
                    raise ImageBuildExecutionCancelled
                raise AssertionError("Expected the test cancellation signal")
            finally:
                finished.set()

        builder._build_and_publish = execute  # type: ignore[method-assign]
        cancellation = ImageBuildCancellation()
        task = asyncio.create_task(
            builder.build_and_publish(provider_input(build()), source_archive(), cancellation)
        )
        await asyncio.to_thread(started.wait, 1)
        task.cancel()
        await asyncio.sleep(0.01)
        assert cancellation.cancelled
        assert response.closed
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()

    asyncio.run(scenario())


def test_image_builder_rejects_the_control_plane_local_docker_transport() -> None:
    with pytest.raises(ValueError, match="remote HTTPS"):
        DockerImageBuilder(
            docker_url="unix:///var/run/docker.sock",
            tls_ca_pem="ca",
            tls_certificate_pem="cert",
            tls_private_key_pem="key",
            registry="ghcr.io",
            registry_authenticator=StaticRegistryAuthenticator("publisher", "secret"),
            max_cpu_millis=1000,
            max_memory_bytes=1024,
        )
