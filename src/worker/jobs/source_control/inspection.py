"""Bounded manifest parsing for a validated source archive; repository code is never run."""

import ast
import asyncio
import json
import re
import tomllib
from collections.abc import Iterable

from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.source_control.source_preparation import SourceInspection
from shared.contracts.source_archive import (
    SourceArchiveContent,
    SourceArchiveFile,
    SourceArchiveInspection,
    SourceArchiveInspector,
)
from worker.errors import WorkerFailure

_MAX_REPORTED_PATHS = 50
_MAX_MANIFEST_BYTES = 256_000
_MAX_PYTHON_MODULES = 100
_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)")


def select_source_import_paths(
    inspection: SourceArchiveInspection,
    exclude_paths: tuple[str, ...],
    approved_warning_paths: tuple[str, ...],
) -> frozenset[str]:
    review_files = {item.path: item for item in inspection.files}
    excluded = set(exclude_paths)
    approved = set(approved_warning_paths)
    if len(excluded) != len(exclude_paths) or len(approved) != len(approved_warning_paths):
        raise WorkerFailure(
            "source_import_review_required",
            "Archive exclusions and warning acknowledgements do not match the reviewed file list",
            kind="invalid",
        )
    if not excluded <= review_files.keys():
        raise WorkerFailure(
            "source_import_review_required",
            "Archive exclusions and warning acknowledgements do not match the reviewed file list",
            kind="invalid",
        )
    warning_paths = {path for path, item in review_files.items() if item.warnings}
    if (
        approved & excluded
        or approved - warning_paths
        or warning_paths != (approved | (warning_paths & excluded))
    ):
        raise WorkerFailure(
            "source_import_review_required",
            "Archive exclusions and warning acknowledgements do not match the reviewed file list",
            kind="invalid",
        )
    metadata_paths = {
        path for path, item in review_files.items() if "repository_metadata" in item.warnings
    }
    if not metadata_paths <= excluded:
        raise WorkerFailure(
            "source_import_metadata_excluded",
            "Git repository metadata must be excluded from a source import",
            kind="invalid",
        )
    paths = frozenset(review_files.keys() - excluded)
    if not paths or ".developers-hub/source-import.json" in paths:
        raise WorkerFailure(
            "source_import_review_required",
            "Archive exclusions and warning acknowledgements do not match the reviewed file list",
            kind="invalid",
        )
    return paths


async def inspect_source_archive(
    inspector: SourceArchiveInspector,
    archive: bytes,
    source_revision: SourceRevision,
    *,
    requested_application_module: str | None = None,
    requested_dependency_manifest_path: str | None = None,
) -> SourceInspection:
    inspection = await asyncio.to_thread(inspector.inspect, archive)
    files = inspection.files
    dockerfiles = tuple(item.path for item in files if item.path.rsplit("/", 1)[-1] == "Dockerfile")
    manifests = tuple(item.path for item in files if _is_dependency_manifest(item.path))
    if (
        requested_dependency_manifest_path is not None
        and requested_dependency_manifest_path not in manifests
    ):
        raise WorkerFailure(
            "dependency_manifest_not_found",
            "The selected dependency manifest does not exist in this source revision",
            kind="invalid",
        )
    contents, scan_limited = await asyncio.to_thread(
        _read_bounded_manifests, inspector, archive, files, manifests
    )
    detected_module, module_scan_limited = await asyncio.to_thread(
        _detect_fastapi_module, inspector, archive, files
    )
    frameworks = _detected_frameworks(contents)
    application_type = (
        "ambiguous"
        if len(frameworks) > 1
        else "unknown"
        if not frameworks
        else "fastapi"
        if frameworks == ("fastapi",)
        else "unsupported"
    )
    workflows = tuple(
        item.path
        for item in files
        if item.path.startswith(".github/workflows/")
        and item.path.rsplit("/", 1)[-1].endswith((".yml", ".yaml"))
    )
    deployment_files = tuple(item.path for item in files if _is_deployment_configuration(item.path))
    reported = (dockerfiles, manifests, workflows, deployment_files)
    warnings = tuple(sorted({warning for item in files for warning in item.warnings}))
    return SourceInspection(
        source_revision=source_revision,
        archive_sha256=inspection.sha256,
        expanded_size_bytes=inspection.expanded_size_bytes,
        application_type=application_type,
        detected_frameworks=frameworks,
        dockerfile_paths=_bounded_paths(dockerfiles),
        dependency_manifest_paths=_bounded_paths(manifests),
        ci_workflow_paths=_bounded_paths(workflows),
        deployment_configuration_paths=_bounded_paths(deployment_files),
        warnings=warnings,
        path_lists_truncated=any(len(paths) > _MAX_REPORTED_PATHS for paths in reported),
        manifest_scan_limited=scan_limited or module_scan_limited,
        application_module=requested_application_module or detected_module,
        dependency_manifest_path=(
            requested_dependency_manifest_path
            if requested_dependency_manifest_path is not None
            else manifests[0]
            if len(manifests) == 1
            else None
        ),
    )


def _bounded_paths(paths: tuple[str, ...]) -> tuple[str, ...]:
    return paths[:_MAX_REPORTED_PATHS]


def _is_dependency_manifest(path: str) -> bool:
    filename = path.rsplit("/", 1)[-1].casefold()
    return filename in {
        "pyproject.toml",
        "pipfile",
        "package.json",
        "setup.py",
        "setup.cfg",
        "requirements.txt",
    } or (filename.startswith("requirements-") and filename.endswith(".txt"))


def _is_deployment_configuration(path: str) -> bool:
    filename = path.rsplit("/", 1)[-1].casefold()
    return filename in {
        "hub.yaml",
        ".env.example",
        "compose.yaml",
        "compose.yml",
        "docker-compose.yaml",
        "docker-compose.yml",
        "fly.toml",
        "render.yaml",
        "vercel.json",
        "procfile",
    } or path.startswith("deployment/")


def _read_bounded_manifests(
    inspector: SourceArchiveInspector,
    archive: bytes,
    files: tuple[SourceArchiveFile, ...],
    manifests: tuple[str, ...],
) -> tuple[tuple[SourceArchiveContent, ...], bool]:
    file_sizes = {item.path: item.size_bytes for item in files}
    readable = tuple(path for path in manifests if file_sizes[path] <= _MAX_MANIFEST_BYTES)
    limited = len(readable) != len(manifests)
    if not readable:
        return (), limited
    return inspector.read_files(archive, frozenset(readable)), limited


def _detect_fastapi_module(
    inspector: SourceArchiveInspector,
    archive: bytes,
    files: tuple[SourceArchiveFile, ...],
) -> tuple[str | None, bool]:
    candidates = tuple(
        item
        for item in files
        if item.path.casefold().endswith(".py") and item.size_bytes <= _MAX_MANIFEST_BYTES
    )
    if not candidates:
        return None, any(item.path.casefold().endswith(".py") for item in files)
    limited = len(candidates) > _MAX_PYTHON_MODULES or any(
        item.path.casefold().endswith(".py") and item.size_bytes > _MAX_MANIFEST_BYTES
        for item in files
    )
    selected = candidates[:_MAX_PYTHON_MODULES]
    contents = inspector.read_files(archive, frozenset(item.path for item in selected))
    detected: set[str] = set()
    for item in contents:
        module_name = _python_module_name(item.path)
        if module_name is None:
            continue
        try:
            document = ast.parse(item.content)
        except (SyntaxError, ValueError, UnicodeDecodeError):
            continue
        fastapi_names: set[str] = set()
        fastapi_modules: set[str] = set()
        for statement in document.body:
            if isinstance(statement, ast.ImportFrom) and statement.module == "fastapi":
                fastapi_names.update(
                    alias.asname or alias.name
                    for alias in statement.names
                    if alias.name == "FastAPI"
                )
            elif isinstance(statement, ast.Import):
                fastapi_modules.update(
                    alias.asname or alias.name.split(".", maxsplit=1)[0]
                    for alias in statement.names
                    if alias.name == "fastapi"
                )
        for statement in document.body:
            value: ast.expr | None
            if isinstance(statement, ast.Assign):
                targets = tuple(
                    target.id for target in statement.targets if isinstance(target, ast.Name)
                )
                value = statement.value
            elif isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
                targets = (statement.target.id,)
                value = statement.value
            else:
                continue
            if value is not None and _calls_fastapi(value, fastapi_names, fastapi_modules):
                detected.update(f"{module_name}:{target}" for target in targets)
    return (next(iter(detected)), False) if len(detected) == 1 else (None, limited)


def _calls_fastapi(node: ast.AST, names: set[str], modules: set[str]) -> bool:
    return any(
        isinstance(item, ast.Call)
        and (
            isinstance(item.func, ast.Name)
            and item.func.id in names
            or isinstance(item.func, ast.Attribute)
            and item.func.attr == "FastAPI"
            and isinstance(item.func.value, ast.Name)
            and item.func.value.id in modules
        )
        for item in ast.walk(node)
    )


def _python_module_name(path: str) -> str | None:
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    if not parts or any(not part.isidentifier() for part in parts):
        return None
    return ".".join(parts)


def _detected_frameworks(contents: tuple[SourceArchiveContent, ...]) -> tuple[str, ...]:
    frameworks: set[str] = set()
    for item in contents:
        filename = item.path.rsplit("/", 1)[-1].casefold()
        if filename == "requirements.txt" or filename.startswith("requirements-"):
            requirements = {
                match.group(1).casefold().replace("_", "-")
                for line in item.content.decode("utf-8", errors="replace").splitlines()
                if not line.lstrip().startswith("#")
                if (match := _REQUIREMENT_NAME.match(line)) is not None
            }
            frameworks.update(_python_frameworks(requirements))
        elif filename == "pyproject.toml":
            try:
                parsed = tomllib.loads(item.content.decode("utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError):
                continue
            frameworks.update(_python_frameworks(_toml_dependency_names(parsed)))
        elif filename == "package.json":
            try:
                parsed_json = json.loads(item.content)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(parsed_json, dict):
                dependencies: set[str] = set()
                for section in ("dependencies", "devDependencies", "peerDependencies"):
                    value = parsed_json.get(section)
                    if isinstance(value, dict):
                        dependencies.update(key.casefold() for key in value)
                if "next" in dependencies:
                    frameworks.add("nextjs")
                if "@nestjs/core" in dependencies:
                    frameworks.add("nestjs")
    return tuple(sorted(frameworks))


def _python_frameworks(names: set[str]) -> set[str]:
    return {name for name in ("fastapi", "django") if name in names}


def _toml_dependency_names(document: dict[str, object]) -> set[str]:
    names: set[str] = set()
    project = document.get("project")
    if isinstance(project, dict):
        dependencies = project.get("dependencies")
        if isinstance(dependencies, list):
            names.update(_requirement_names(dependencies))
        optional = project.get("optional-dependencies")
        if isinstance(optional, dict):
            for values in optional.values():
                if isinstance(values, list):
                    names.update(_requirement_names(values))
    tool = document.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    if isinstance(poetry, dict):
        dependencies = poetry.get("dependencies")
        if isinstance(dependencies, dict):
            names.update(str(name).casefold().replace("_", "-") for name in dependencies)
    return names


def _requirement_names(values: Iterable[object]) -> set[str]:
    return {
        match.group(1).casefold().replace("_", "-")
        for value in values
        if isinstance(value, str)
        if (match := _REQUIREMENT_NAME.match(value)) is not None
    }
