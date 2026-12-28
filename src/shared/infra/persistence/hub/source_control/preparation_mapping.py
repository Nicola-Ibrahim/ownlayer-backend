"""Map durable source preparations and bounded inspection snapshots."""

from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.source_control.source_preparation import (
    SourceInspection,
    SourcePreparation,
    SourcePreparationStatus,
)
from shared.infra.persistence.hub.source_control.preparation_models import SourcePreparationRow


def source_preparation_values(preparation: SourcePreparation) -> dict[str, object]:
    inspection = preparation.result
    result: dict[str, object] | None = None
    if inspection is not None:
        result = {
            "source_commit_sha": inspection.source_revision.commit_sha,
            "archive_sha256": inspection.archive_sha256,
            "expanded_size_bytes": inspection.expanded_size_bytes,
            "application_type": inspection.application_type,
            "detected_frameworks": list(inspection.detected_frameworks),
            "dockerfile_paths": list(inspection.dockerfile_paths),
            "dependency_manifest_paths": list(inspection.dependency_manifest_paths),
            "ci_workflow_paths": list(inspection.ci_workflow_paths),
            "deployment_configuration_paths": list(inspection.deployment_configuration_paths),
            "warnings": list(inspection.warnings),
            "path_lists_truncated": inspection.path_lists_truncated,
            "manifest_scan_limited": inspection.manifest_scan_limited,
            "application_module": inspection.application_module,
            "dependency_manifest_path": inspection.dependency_manifest_path,
        }
    return {
        "id": preparation.id,
        "project_id": preparation.project_id,
        "repository_id": preparation.repository_id,
        "requested_ref": preparation.requested_ref,
        "status": preparation.status.value,
        "generation": preparation.generation,
        "version": preparation.version,
        "attempts": preparation.attempts,
        "created_at": preparation.created_at,
        "next_attempt_at": preparation.next_attempt_at,
        "deadline_at": preparation.deadline_at,
        "claim_token": preparation.claim_token,
        "claim_expires_at": preparation.claim_expires_at,
        "completed_at": preparation.completed_at,
        "inspection": result,
        "failure_code": preparation.failure_code,
        "application_module": preparation.application_module,
        "dependency_manifest_path": preparation.dependency_manifest_path,
    }


def source_preparation_from_row(row: SourcePreparationRow) -> SourcePreparation:
    return SourcePreparation(
        id=row.id,
        project_id=row.project_id,
        repository_id=row.repository_id,
        requested_ref=row.requested_ref,
        status=SourcePreparationStatus(row.status),
        generation=row.generation,
        version=row.version,
        attempts=row.attempts,
        created_at=row.created_at,
        next_attempt_at=row.next_attempt_at,
        deadline_at=row.deadline_at,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
        completed_at=row.completed_at,
        result=_inspection_from_data(row.inspection),
        failure_code=row.failure_code,
        application_module=row.application_module,
        dependency_manifest_path=row.dependency_manifest_path,
    )


def _inspection_from_data(data: dict[str, object] | None) -> SourceInspection | None:
    if data is None:
        return None
    lists = (
        "detected_frameworks",
        "dockerfile_paths",
        "dependency_manifest_paths",
        "ci_workflow_paths",
        "deployment_configuration_paths",
        "warnings",
    )
    if any(not isinstance(data.get(name), list) for name in lists):
        raise ValueError("Persisted source inspection is malformed.")
    path_lists_truncated = data.get("path_lists_truncated")
    manifest_scan_limited = data.get("manifest_scan_limited")
    if not isinstance(path_lists_truncated, bool) or not isinstance(manifest_scan_limited, bool):
        raise ValueError("Persisted source inspection is malformed.")
    return SourceInspection(
        source_revision=SourceRevision(_string(data.get("source_commit_sha"))),
        archive_sha256=_string(data.get("archive_sha256")),
        expanded_size_bytes=_integer(data.get("expanded_size_bytes")),
        application_type=_string(data.get("application_type")),
        detected_frameworks=_strings(data["detected_frameworks"]),
        dockerfile_paths=_strings(data["dockerfile_paths"]),
        dependency_manifest_paths=_strings(data["dependency_manifest_paths"]),
        ci_workflow_paths=_strings(data["ci_workflow_paths"]),
        deployment_configuration_paths=_strings(data["deployment_configuration_paths"]),
        warnings=_strings(data["warnings"]),
        path_lists_truncated=path_lists_truncated,
        manifest_scan_limited=manifest_scan_limited,
        application_module=_optional_string(data.get("application_module")),
        dependency_manifest_path=_optional_string(data.get("dependency_manifest_path")),
    )


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("Persisted source inspection is malformed.")
    return tuple(value)


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Persisted source preparation is malformed.")
    return value


def _integer(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Persisted source preparation is malformed.")
    return value


def _optional_string(value: object) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError("Persisted source preparation is malformed.")
    return value
