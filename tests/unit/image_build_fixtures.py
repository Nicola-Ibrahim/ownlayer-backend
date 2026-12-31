"""Helpers for business tests that start from Worker execution observations."""

from dataclasses import replace
from datetime import datetime, timedelta
from uuid import uuid4

from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuild, ImageBuildStatus


def running_build(build: ImageBuild, *, at: datetime | None = None) -> ImageBuild:
    started_at = at or (build.created_at + timedelta(seconds=1))
    return replace(
        build,
        status=ImageBuildStatus.RUNNING,
        version=build.version + 1,
        attempts=build.attempts + 1,
        started_at=started_at,
    )


def worker_failed_build(
    build: ImageBuild,
    *,
    code: str = "builder_unavailable",
    at: datetime | None = None,
) -> ImageBuild:
    started = running_build(build, at=at)
    started_at = started.started_at
    assert started_at is not None
    completed_at = started_at + timedelta(seconds=1)
    return started.apply_worker_result(
        generation=started.generation,
        expected_version=started.version,
        attempt=started.attempts,
        outcome="failed",
        started_at=started_at,
        completed_at=completed_at,
        failure_code=code,
    )


def worker_succeeded_build(
    build: ImageBuild,
    *,
    digest: str = "sha256:" + "b" * 64,
) -> ImageBuild:
    started_at = build.created_at + timedelta(seconds=1)
    completed_at = build.created_at + timedelta(seconds=3)
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=build.id,
        project_id=build.project_id,
        repository_id=build.repository_id,
        source_revision=build.source_revision,
        configuration_digest=build.configuration_digest,
        architecture=build.architecture,
        registry="ghcr.io",
        image_repository="projects/service",
        digest=digest,
        created_at=started_at + timedelta(seconds=1),
    )
    return build.apply_worker_result(
        generation=build.generation,
        expected_version=build.version,
        attempt=max(1, build.attempts),
        outcome="succeeded",
        started_at=started_at,
        completed_at=completed_at,
        artifact=artifact,
    )
