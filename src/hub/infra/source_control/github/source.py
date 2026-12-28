"""SourceOperations responsibilities for the GitHub REST provider."""

import asyncio
import re
import stat
import zlib
from io import BytesIO
from urllib.parse import quote, urljoin, urlsplit
from zipfile import BadZipFile, ZipFile

import httpx

from hub.application.interfaces.delivery import GitHubCommit, GitHubSourceArchive
from hub.application.interfaces.source_control import MAX_SOURCE_ARCHIVE_BYTES, GitHubInstallation
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.source_revision import SourceRevision
from hub.integrations.github.client import GitHubClient

_REPOSITORY_PATH = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}\Z")
_MAX_ARCHIVE_FILES = 20_000
_MAX_ARCHIVE_FILE_BYTES = 100_000_000
_MAX_ARCHIVE_EXPANDED_BYTES = 500_000_000
_SOURCE_ARCHIVE_TIMEOUT_SECONDS = 30


class GitHubSource:
    def __init__(self, client: GitHubClient) -> None:
        self.client = client

    async def resolve_commit(
        self, credential: GitHubInstallation, repository: str, ref: str
    ) -> GitHubCommit:
        if not ref or len(ref) > 255:
            raise HubApplicationError(
                "source_ref_invalid", "Source reference is invalid", kind="invalid"
            )
        data = await self.client.request(
            credential,
            "GET",
            f"/repos/{repository}/commits/{quote(ref, safe='')}",
        )
        sha = self.client.required_string(self.client.response_object(data).get("sha"))
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha):
            raise self.client.invalid_response()
        return GitHubCommit(sha=sha)

    async def get_source_archive(
        self, credential: GitHubInstallation, repository: str, revision: SourceRevision
    ) -> GitHubSourceArchive:
        if (
            not isinstance(repository, str)
            or not _REPOSITORY_PATH.fullmatch(repository)
            or ".." in repository
            or not isinstance(revision, SourceRevision)
        ):
            raise HubApplicationError(
                "source_revision_invalid", "Source revision is invalid", kind="invalid"
            )
        encoded_repository = "/".join(quote(part, safe="") for part in repository.split("/"))
        chunks: list[bytes] = []
        size = 0
        current_url = f"/repos/{encoded_repository}/zipball/{revision.commit_sha}"
        allowed_hosts = {urlsplit(self.client.api_url).hostname, "codeload.github.com"}
        try:
            async with asyncio.timeout(_SOURCE_ARCHIVE_TIMEOUT_SECONDS):
                client, headers = await self.client.authenticated_client(credential)
                async with client:
                    for redirect_count in range(6):
                        async with client.stream(
                            "GET", current_url, headers=headers, follow_redirects=False
                        ) as response:
                            if response.status_code in {301, 302, 303, 307, 308}:
                                location = response.headers.get("location")
                                if location is None:
                                    raise self.client.invalid_response()
                                destination = urljoin(str(response.url), location)
                                parsed_destination = urlsplit(destination)
                                try:
                                    destination_port = parsed_destination.port
                                except ValueError as error:
                                    raise self.client.invalid_response() from error
                                if (
                                    parsed_destination.scheme != "https"
                                    or parsed_destination.hostname not in allowed_hosts
                                    or parsed_destination.username is not None
                                    or parsed_destination.password is not None
                                    or destination_port not in {None, 443}
                                ):
                                    raise self.client.invalid_response()
                                if redirect_count == 5:
                                    raise self.client.invalid_response()
                                response_origin = (
                                    response.url.scheme,
                                    response.url.host,
                                    response.url.port or 443,
                                )
                                destination_origin = (
                                    parsed_destination.scheme,
                                    parsed_destination.hostname,
                                    destination_port or 443,
                                )
                                current_url = destination
                                # The connector token is only valid for the configured API
                                # origin. An allowed archive host never receives it.
                                if destination_origin != response_origin:
                                    headers = {}
                                continue

                            self.client.check_response(response)
                            if (
                                response.url.scheme != "https"
                                or response.url.host not in allowed_hosts
                                or response.url.port not in {None, 443}
                            ):
                                raise self.client.invalid_response()
                            content_length = response.headers.get("content-length")
                            if content_length is not None:
                                try:
                                    if int(content_length) > MAX_SOURCE_ARCHIVE_BYTES:
                                        raise self.client.archive_too_large()
                                except ValueError as error:
                                    raise self.client.invalid_response() from error
                            async for chunk in response.aiter_bytes():
                                size += len(chunk)
                                if size > MAX_SOURCE_ARCHIVE_BYTES:
                                    raise self.client.archive_too_large()
                                chunks.append(chunk)
                            break
                    else:
                        raise self.client.invalid_response()
        except (httpx.HTTPError, TimeoutError) as error:
            raise HubApplicationError(
                "provider_unavailable", "GitHub is unavailable", kind="unavailable"
            ) from error
        content = b"".join(chunks)
        await asyncio.to_thread(self._validate_source_archive, content)
        return GitHubSourceArchive(source_revision=revision, content=content)

    @classmethod
    def _validate_source_archive(cls, content: bytes) -> None:
        if not content or len(content) > MAX_SOURCE_ARCHIVE_BYTES:
            raise GitHubClient.invalid_response()
        try:
            with ZipFile(BytesIO(content)) as archive:
                entries = archive.infolist()
                if not entries or len(entries) > _MAX_ARCHIVE_FILES:
                    raise GitHubClient.invalid_response()
                root: str | None = None
                path_types: dict[str, int] = {}
                expanded_size = 0
                file_count = 0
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
                        raise GitHubClient.invalid_response()
                    parts = name.rstrip("/").split("/")
                    if (
                        not parts
                        or any(part in {"", ".", ".."} for part in parts)
                        or (root is not None and parts[0] != root)
                    ):
                        raise GitHubClient.invalid_response()
                    root = parts[0]
                    if len(parts) == 1 and not entry.is_dir():
                        raise GitHubClient.invalid_response()
                    canonical_path = "/".join(parts)
                    is_directory = entry.is_dir()
                    if canonical_path in path_types or any(
                        path_types.get("/".join(parts[:index])) == stat.S_IFREG
                        for index in range(1, len(parts))
                    ):
                        raise GitHubClient.invalid_response()
                    mode = entry.external_attr >> 16
                    file_type = stat.S_IFMT(mode)
                    if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
                        raise GitHubClient.invalid_response()
                    if (file_type == stat.S_IFDIR) != is_directory and file_type != 0:
                        raise GitHubClient.invalid_response()
                    if not is_directory and any(
                        path.startswith(canonical_path + "/") for path in path_types
                    ):
                        raise GitHubClient.invalid_response()
                    path_types[canonical_path] = stat.S_IFDIR if is_directory else stat.S_IFREG
                    if is_directory:
                        continue
                    file_count += 1
                    if entry.file_size > _MAX_ARCHIVE_FILE_BYTES:
                        raise GitHubClient.archive_too_large()
                    expanded_size += entry.file_size
                    if expanded_size > _MAX_ARCHIVE_EXPANDED_BYTES:
                        raise GitHubClient.archive_too_large()
                    actual_size = 0
                    with archive.open(entry) as source_file:
                        while chunk := source_file.read(64 * 1024):
                            actual_size += len(chunk)
                            if actual_size > _MAX_ARCHIVE_FILE_BYTES:
                                raise GitHubClient.archive_too_large()
                    if actual_size != entry.file_size:
                        raise GitHubClient.invalid_response()
                if file_count == 0:
                    raise GitHubClient.invalid_response()
        except (
            BadZipFile,
            EOFError,
            NotImplementedError,
            OSError,
            RuntimeError,
            ValueError,
            zlib.error,
        ) as error:
            raise GitHubClient.invalid_response() from error
