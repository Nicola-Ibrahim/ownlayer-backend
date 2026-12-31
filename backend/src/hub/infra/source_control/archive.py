"""Bounded, non-extracting inspection of customer source ZIP files."""

import hashlib
import stat
import zlib
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from hub.application.interfaces.source_control import (
    MAX_SOURCE_ARCHIVE_BYTES,
    MAX_SOURCE_IMPORT_CONTENT_BYTES,
    SourceArchiveContent,
    SourceArchiveFile,
    SourceArchiveInspection,
    SourceArchiveInspector,
    SourceArchiveWarning,
)
from hub.application.shared.errors import HubApplicationError

_MAX_ARCHIVE_FILES = 20_000
_MAX_FILE_BYTES = 100_000_000
_MAX_EXPANDED_BYTES = 500_000_000
_DEVELOPMENT_ARTIFACTS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}


class ZipSourceArchiveInspector(SourceArchiveInspector):
    def inspect(self, archive: bytes) -> SourceArchiveInspection:
        if not isinstance(archive, bytes) or not archive:
            raise self._invalid_archive()
        if len(archive) > MAX_SOURCE_ARCHIVE_BYTES:
            raise self._archive_too_large()
        archive_hash = hashlib.sha256(archive).hexdigest()
        try:
            with ZipFile(BytesIO(archive)) as source:
                entries = source.infolist()
                if not entries or len(entries) > _MAX_ARCHIVE_FILES:
                    raise self._invalid_archive()
                root: str | None = None
                paths: dict[str, int] = {}
                files: list[SourceArchiveFile] = []
                expanded_size = 0
                for entry in entries:
                    parts = self._parts(entry.filename)
                    if root is not None and parts[0] != root:
                        raise self._invalid_archive()
                    root = parts[0]
                    is_directory = entry.is_dir()
                    canonical_path = "/".join(parts)
                    file_type = stat.S_IFMT(entry.external_attr >> 16)
                    if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
                        raise self._invalid_archive()
                    if (file_type == stat.S_IFDIR) != is_directory and file_type != 0:
                        raise self._invalid_archive()
                    if canonical_path in paths or any(
                        paths.get("/".join(parts[:index])) == stat.S_IFREG
                        for index in range(1, len(parts))
                    ):
                        raise self._invalid_archive()
                    if not is_directory and any(
                        previous.startswith(canonical_path + "/") for previous in paths
                    ):
                        raise self._invalid_archive()
                    paths[canonical_path] = stat.S_IFDIR if is_directory else stat.S_IFREG
                    if is_directory:
                        continue
                    if len(parts) < 2:
                        raise self._invalid_archive()
                    if entry.file_size > _MAX_FILE_BYTES:
                        raise self._archive_too_large()
                    expanded_size += entry.file_size
                    if expanded_size > _MAX_EXPANDED_BYTES:
                        raise self._archive_too_large()
                    file_hash = hashlib.sha256()
                    actual_size = 0
                    with source.open(entry) as file:
                        while chunk := file.read(64 * 1024):
                            actual_size += len(chunk)
                            if actual_size > _MAX_FILE_BYTES:
                                raise self._archive_too_large()
                            file_hash.update(chunk)
                    if actual_size != entry.file_size:
                        raise self._invalid_archive()
                    relative_path = "/".join(parts[1:])
                    files.append(
                        SourceArchiveFile(
                            path=relative_path,
                            size_bytes=actual_size,
                            sha256=file_hash.hexdigest(),
                            warnings=self._warnings(relative_path),
                        )
                    )
                if not files:
                    raise self._invalid_archive()
        except HubApplicationError:
            raise
        except (
            BadZipFile,
            EOFError,
            NotImplementedError,
            OSError,
            RuntimeError,
            ValueError,
            zlib.error,
        ) as error:
            raise self._invalid_archive() from error
        files.sort(key=lambda item: item.path)
        return SourceArchiveInspection(
            sha256=archive_hash,
            expanded_size_bytes=expanded_size,
            files=tuple(files),
        )

    def read_files(self, archive: bytes, paths: frozenset[str]) -> tuple[SourceArchiveContent, ...]:
        inspection = self.inspect(archive)
        available = {item.path for item in inspection.files}
        if not paths or not paths <= available:
            raise self._invalid_archive()
        contents: list[SourceArchiveContent] = []
        total_size = 0
        with ZipFile(BytesIO(archive)) as source:
            for entry in source.infolist():
                parts = self._parts(entry.filename)
                if entry.is_dir():
                    continue
                relative_path = "/".join(parts[1:])
                if relative_path not in paths:
                    continue
                content = bytearray()
                with source.open(entry) as file:
                    while chunk := file.read(64 * 1024):
                        total_size += len(chunk)
                        if total_size > MAX_SOURCE_IMPORT_CONTENT_BYTES:
                            raise self._archive_too_large()
                        content.extend(chunk)
                mode = entry.external_attr >> 16
                contents.append(
                    SourceArchiveContent(
                        path=relative_path,
                        content=bytes(content),
                        executable=bool(mode & 0o111),
                    )
                )
        if {item.path for item in contents} != paths:
            raise self._invalid_archive()
        return tuple(sorted(contents, key=lambda item: item.path))

    @staticmethod
    def _parts(filename: str) -> tuple[str, ...]:
        if (
            not filename
            or len(filename) > 1024
            or "\\" in filename
            or "\x00" in filename
            or ":" in filename
            or filename.startswith("/")
            or any(ord(char) < 32 or ord(char) == 127 for char in filename)
        ):
            raise ZipSourceArchiveInspector._invalid_archive()
        parts = tuple(filename.rstrip("/").split("/"))
        if not parts or any(part in {"", ".", ".."} for part in parts):
            raise ZipSourceArchiveInspector._invalid_archive()
        return parts

    @staticmethod
    def _warnings(path: str) -> tuple[SourceArchiveWarning, ...]:
        parts = tuple(part.casefold() for part in path.split("/"))
        basename = parts[-1]
        warnings: set[SourceArchiveWarning] = set()
        if (basename == ".env" or basename.startswith(".env.")) and basename not in {
            ".env.example",
            ".env.sample",
            ".env.template",
        }:
            warnings.add("environment_file")
        if basename.startswith(("id_rsa", "id_ed25519", "id_ecdsa")) or basename.endswith(
            (".pem", ".key", ".p12", ".pfx")
        ):
            warnings.add("private_key_or_certificate")
        if basename.endswith((".sql", ".dump", ".sqlite", ".sqlite3", ".db")):
            warnings.add("database_or_dump_file")
        if any(word in basename for word in ("secret", "credential", "password")):
            warnings.add("credential_named_file")
        if any(part in _DEVELOPMENT_ARTIFACTS for part in parts):
            warnings.add("local_development_artifact")
        if ".git" in parts:
            warnings.add("repository_metadata")
        if parts[0] == ".github" and "workflows" in parts[1:]:
            warnings.add("ci_workflow")
        if basename in {".ds_store", "thumbs.db"}:
            warnings.add("local_development_artifact")
        return tuple(sorted(warnings))

    @staticmethod
    def _invalid_archive() -> HubApplicationError:
        return HubApplicationError(
            "source_archive_invalid",
            "Source upload is not a supported safe ZIP archive",
            kind="invalid",
        )

    @staticmethod
    def _archive_too_large() -> HubApplicationError:
        return HubApplicationError(
            "source_archive_too_large",
            "Source archive exceeds the supported size limits",
            kind="response_too_large",
        )
