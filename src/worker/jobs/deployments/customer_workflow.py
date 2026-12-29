"""Dispatch and reconcile customer-owned deployment workflows."""

from datetime import datetime, timedelta
from uuid import UUID

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentStatus,
)
from hub.domain.errors import DomainError, TransitionViolation
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.services.active_release import ActiveServiceRelease
from worker.jobs.deployments.contracts import (
    ApplicationDeploymentExecutionRepository,
    ApplicationDeploymentTransitionCandidate,
    CustomerWorkflowDeploymentProvider,
    ExternalDeploymentProviderFailure,
)

_POLL_INTERVAL = timedelta(seconds=15)
_RUN_VISIBILITY_TIMEOUT = timedelta(minutes=10)


class CustomerWorkflowApplicationDeploymentJob:
    def __init__(
        self,
        repository: ApplicationDeploymentExecutionRepository,
        provider: CustomerWorkflowDeploymentProvider,
    ) -> None:
        self._repository = repository
        self._provider = provider

    async def execute(
        self, *, deployment_id: UUID, generation: int, version: int | None = None
    ) -> bool:
        candidate = await self._repository.external_candidate(
            deployment_id=deployment_id, generation=generation
        )
        if candidate is None:
            return False
        if version is not None and candidate.deployment.version != version:
            return False

        deployment = candidate.deployment
        now = candidate.observed_at
        if deployment.status is ApplicationDeploymentStatus.REQUESTED:
            try:
                started = deployment.start_external(generation=generation, now=now)
                started = started.continue_external_observation(
                    next_observation_at=now + _POLL_INTERVAL
                )
            except TransitionViolation:
                return False
            if not await self._repository.persist_external_transition(
                expected=candidate,
                deployment=started,
                next_observation_at=started.next_observation_at,
            ):
                return False
            try:
                run_id = await self._provider.dispatch(started)
                if run_id is not None:
                    await self._record_dispatched_run(
                        deployment_id=started.id,
                        generation=generation,
                        run_id=run_id,
                    )
            except ExternalDeploymentProviderFailure as error:
                if not error.side_effect_may_have_started and not error.retryable:
                    await self._fail_current(started, error.code)
            return True

        try:
            observation = await self._provider.observe(deployment)
        except ExternalDeploymentProviderFailure as error:
            if not error.retryable:
                return await self._fail_candidate(candidate, error.code)
            if now - deployment.created_at >= _RUN_VISIBILITY_TIMEOUT:
                return await self._fail_candidate(candidate, "workflow_observation_timeout")
            return await self._continue_candidate(candidate, now + _POLL_INTERVAL)

        observed_at = observation.observed_at
        updated = deployment
        active_release = None
        completed_onboarding: ProjectOnboarding | None = None
        if observation.run_id is not None and deployment.external_workflow_run_id is None:
            updated = deployment.record_external_workflow_run(run_id=observation.run_id)

        if observation.status == "succeeded":
            assert observation.run_id is not None
            assert observation.endpoint is not None
            if candidate.service_id is None:
                updated = updated.fail_external(
                    failure_code="service_identity_missing", now=observed_at
                )
            else:
                if updated.status is ApplicationDeploymentStatus.DEPLOYING:
                    updated = updated.record_external_endpoint(
                        endpoint=observation.endpoint,
                        now=observed_at,
                        next_observation_at=observed_at + _POLL_INTERVAL,
                    )
                updated = updated.verify_external_health(healthy=True, now=observed_at)
                active_release = ActiveServiceRelease.verify(
                    deployment=updated, service_id=candidate.service_id
                )
                if not active_release.supersedes(candidate.active_release):
                    active_release = None
                onboarding = candidate.onboarding
                if (
                    active_release is not None
                    and onboarding is not None
                    and onboarding.parameters is not None
                    and updated.project_environment_id is not None
                    and updated.ready_at is not None
                    and onboarding.parameters.production_environment_id
                    == updated.project_environment_id
                    and onboarding.completed_at is None
                ):
                    try:
                        completed_onboarding = onboarding.record_production_deployment(
                            deployment_id=updated.id,
                            environment_id=updated.project_environment_id,
                            completed_at=updated.ready_at,
                        )
                    except DomainError:
                        completed_onboarding = None
            next_observation_at = None
        elif observation.status == "failed":
            updated = updated.fail_external(failure_code="workflow_failed", now=observed_at)
            next_observation_at = None
        elif (
            observation.status == "not_found"
            and observed_at - deployment.created_at >= _RUN_VISIBILITY_TIMEOUT
        ):
            updated = updated.fail_external(
                failure_code="workflow_run_not_observed", now=observed_at
            )
            next_observation_at = None
        else:
            if updated.version == deployment.version:
                updated = updated.continue_external_observation(
                    next_observation_at=observed_at + _POLL_INTERVAL
                )
            next_observation_at = observed_at + _POLL_INTERVAL

        return await self._repository.persist_external_transition(
            expected=candidate,
            deployment=updated,
            next_observation_at=next_observation_at,
            active_release=active_release,
            onboarding=completed_onboarding,
        )

    async def _record_dispatched_run(
        self, *, deployment_id: UUID, generation: int, run_id: str
    ) -> None:
        candidate = await self._repository.external_candidate(
            deployment_id=deployment_id, generation=generation
        )
        if candidate is None or candidate.deployment.external_workflow_run_id is not None:
            return
        updated = candidate.deployment.record_external_workflow_run(run_id=run_id)
        if updated == candidate.deployment:
            return
        await self._repository.persist_external_transition(
            expected=candidate,
            deployment=updated,
            next_observation_at=candidate.observed_at + _POLL_INTERVAL,
        )

    async def _continue_candidate(
        self, candidate: ApplicationDeploymentTransitionCandidate, next_observation_at: datetime
    ) -> bool:
        deployment = candidate.deployment.continue_external_observation(
            next_observation_at=next_observation_at
        )
        return await self._repository.persist_external_transition(
            expected=candidate,
            deployment=deployment,
            next_observation_at=next_observation_at,
        )

    async def _fail_candidate(
        self, candidate: ApplicationDeploymentTransitionCandidate, failure_code: str
    ) -> bool:
        deployment = candidate.deployment.fail_external(
            failure_code=failure_code,
            now=candidate.observed_at,
        )
        return await self._repository.persist_external_transition(
            expected=candidate,
            deployment=deployment,
            next_observation_at=None,
        )

    async def _fail_current(self, deployment: ApplicationDeployment, failure_code: str) -> bool:
        candidate = await self._repository.external_candidate(
            deployment_id=deployment.id,
            generation=deployment.generation,
        )
        if candidate is None or candidate.deployment != deployment:
            return False
        return await self._fail_candidate(candidate, failure_code)
