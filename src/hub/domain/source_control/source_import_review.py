"""Business rules for accepting reviewed source archive decisions."""

from collections.abc import Mapping

from hub.domain.errors import DomainError

REVIEW_REQUIRED = (
    "Archive exclusions and warning acknowledgements do not match the reviewed file list"
)
METADATA_EXCLUSION_REQUIRED = "Git repository metadata must be excluded from a source import"
RESERVED_IMPORT_MARKER = ".developers-hub/source-import.json"


def select_source_import_paths(
    file_warnings: Mapping[str, tuple[str, ...]],
    exclude_paths: tuple[str, ...],
    approved_warning_paths: tuple[str, ...],
) -> frozenset[str]:
    """Validate review decisions and return paths safe to publish."""
    excluded = set(exclude_paths)
    approved = set(approved_warning_paths)
    if len(excluded) != len(exclude_paths) or len(approved) != len(approved_warning_paths):
        raise DomainError(REVIEW_REQUIRED, code="source_import_review_required")
    if not excluded <= file_warnings.keys():
        raise DomainError(REVIEW_REQUIRED, code="source_import_review_required")

    warning_paths = {path for path, warnings in file_warnings.items() if warnings}
    if (
        approved & excluded
        or approved - warning_paths
        or warning_paths != (approved | (warning_paths & excluded))
    ):
        raise DomainError(REVIEW_REQUIRED, code="source_import_review_required")

    metadata_paths = {
        path for path, warnings in file_warnings.items() if "repository_metadata" in warnings
    }
    if not metadata_paths <= excluded:
        raise DomainError(METADATA_EXCLUSION_REQUIRED, code="source_import_metadata_excluded")

    paths = frozenset(file_warnings.keys() - excluded)
    if not paths or RESERVED_IMPORT_MARKER in paths:
        raise DomainError(REVIEW_REQUIRED, code="source_import_review_required")
    return paths
