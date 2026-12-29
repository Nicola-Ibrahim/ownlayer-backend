"""Dispatch and reconcile customer-owned GitHub Actions build workflows."""

from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuild, ImageBuildStatus
from hub.domain.errors import TransitionViolation
from worker.jobs.builds.contracts import (
    CustomerWorkflowImageBuildProvider,
    ExternalImageBuildProviderFailure,
    ImageBuildExecutionRepository,
    ImageBuildTransitionCandidate,
)

_POLL_INTERVAL = timedelta(seconds=15)
_RUN_VISIBILITY_TIMEOUT = timedelta(minutes=10)


class CustomerWorkflowImageBuildJob:
    def __init__(
        self,
        repository: ImageBuildExecutionRepository,
        provider: CustomerWorkflowImageBuildProvider,
    ) -> None:
        self._repository = repository
        self._provider = provider

    async def execute(self, *, build_id: UUID, generation: int, version: int | None = None) -> bool:
        candidate = await self._repository.external_candidate(
            build_id=build_id,
            generation=generation,
        )
        if candidate is None:
            return False
        if version is not None and candidate.build.version != version:
            return False

        build = candidate.build
        now = candidate.observed_at
        if build.status is ImageBuildStatus.QUEUED:
            try:
                started = build.start_external(generation=generation, now=now)
            except TransitionViolation:
                return False
            if not await self._repository.persist_external_transition(
                expected=candidate,
                build=started,
                next_observation_at=now + _POLL_INTERVAL,
            ):
                return False
            try:
                run_id = await self._provider.dispatch(started)
                if run_id is not None:
                    await self._record_dispatched_run(
                        build_id=started.id,
                        generation=generation,
                        run_id=run_id,
                    )
            except ExternalImageBuildProviderFailure as error:
                if not error.side_effect_may_have_started:
                    await self._fail_unobserved(started, error.code)
            return True

        try:
            observation = await self._provider.observe(build)
        except ExternalImageBuildProviderFailure as error:
            if not error.retryable:
                failed = (
                    build.fail_external(
                        failure_code=error.code,
                        now=now,
                    )
                    if build.external_workflow_run_id is not None
                    else build.fail_external_dispatch(
                        failure_code=error.code,
                        now=now,
                    )
                )
                await self._repository.persist_external_transition(
                    expected=candidate,
                    build=failed,
                    next_observation_at=None,
                )
                return True
            if build.started_at is not None and now - build.started_at >= _RUN_VISIBILITY_TIMEOUT:
                failed = (
                    build.fail_external_dispatch(
                        failure_code="workflow_run_not_observed",
                        now=now,
                    )
                    if build.external_workflow_run_id is None
                    else build.fail_external(
                        failure_code="workflow_run_unavailable",
                        now=now,
                    )
                )
                await self._repository.persist_external_transition(
                    expected=candidate,
                    build=failed,
                    next_observation_at=None,
                )
                return True
            await self._repository.persist_external_transition(
                expected=candidate,
                build=build.continue_external_observation(),
                next_observation_at=now + _POLL_INTERVAL,
            )
            return True

        updated = build
        if observation.run_id is not None and build.external_workflow_run_id is None:
            updated = build.record_external_workflow_run(run_id=observation.run_id)

        if observation.status == "succeeded":
            assert observation.run_id is not None
            assert observation.image_digest is not None
            assert observation.image_repository is not None
            artifact = OciImageArtifact(
                id=uuid5(NAMESPACE_URL, f"developers-hub:build-artifact:{build.id}"),
                build_id=build.id,
                project_id=build.project_id,
                repository_id=build.repository_id,
                source_revision=build.source_revision,
                configuration_digest=build.configuration_digest,
                architecture=build.architecture,
                registry="ghcr.io",
                image_repository=observation.image_repository,
                digest=observation.image_digest,
                created_at=now,
            )
            updated = build.succeed_external(
                artifact=artifact,
                now=now,
                workflow_run_id=observation.run_id,
            )
            next_observation_at = None
        elif observation.status == "failed":
            assert observation.run_id is not None
            updated = build.fail_external(
                failure_code="workflow_failed",
                now=now,
                workflow_run_id=observation.run_id,
            )
            next_observation_at = None
        elif (
            observation.status == "not_found"
            and updated.started_at is not None
            and now - updated.started_at >= _RUN_VISIBILITY_TIMEOUT
        ):
            updated = (
                updated.fail_external_dispatch(
                    failure_code="workflow_run_not_observed",
                    now=now,
                )
                if updated.external_workflow_run_id is None
                else updated.fail_external(
                    failure_code="workflow_run_unavailable",
                    now=now,
                )
            )
            next_observation_at = None
        else:
            if updated.version == build.version:
                updated = updated.continue_external_observation()
            next_observation_at = now + _POLL_INTERVAL

        await self._repository.persist_external_transition(
            expected=candidate,
            build=updated,
            next_observation_at=next_observation_at,
        )
        return True

    async def cancel(self, *, build_id: UUID, generation: int) -> bool:
        candidate = await self._repository.external_cancellation_candidate(
            build_id=build_id,
            generation=generation,
        )
        if candidate is None:
            return False
        if not await self._provider.cancel(candidate.build):
            return True
        confirmed = candidate.build.confirm_external_cancellation(now=candidate.observed_at)
        return await self._repository.persist_external_cancellation(
            expected=candidate,
            build=confirmed,
        )

    async def _fail_unobserved(
        self,
        build: ImageBuild,
        failure_code: str,
        candidate: ImageBuildTransitionCandidate | None = None,
    ) -> None:
        if candidate is None:
            candidate = await self._repository.external_candidate(
                build_id=build.id,
                generation=build.generation,
            )
        if candidate is None or candidate.build != build:
            return
        failed = build.fail_external_dispatch(
            failure_code=failure_code,
            now=candidate.observed_at,
        )
        await self._repository.persist_external_transition(
            expected=candidate,
            build=failed,
            next_observation_at=None,
        )

    async def _record_dispatched_run(self, *, build_id: UUID, generation: int, run_id: str) -> None:
        candidate = await self._repository.external_candidate(
            build_id=build_id, generation=generation
        )
        if candidate is None or candidate.build.external_workflow_run_id is not None:
            return
        updated = candidate.build.record_external_workflow_run(run_id=run_id)
        if updated == candidate.build:
            return
        await self._repository.persist_external_transition(
            expected=candidate,
            build=updated,
            next_observation_at=candidate.observed_at + _POLL_INTERVAL,
        )
