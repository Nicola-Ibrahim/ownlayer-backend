"""Worker lease and result behavior for customer-owned deployment workflows."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentContextRequest,
    DeploymentEndpointContext,
)
from worker.jobs.deployments.contracts import ExternalDeploymentObservation
from worker.jobs.deployments.customer_workflow_execute import ExecuteCustomerDeploymentWorkflowJob
from worker.jobs.deployments.execution_contracts import DeploymentExecutionLease

NOW = datetime(2026, 12, 14, 12, tzinfo=UTC)


def _context(*, status="requested", version=0, run_id=None):
    return CustomerWorkflowDeploymentContext(
        deployment_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        build_id=uuid4(),
        project_environment_id=uuid4(),
        generation=1,
        version=version,
        attempt=0,
        status=status,
        source_commit_sha="a" * 40,
        configuration_digest="b" * 64,
        image_digest="sha256:" + "c" * 64,
        service_name="api",
        external_workflow_run_id=run_id,
    )


class _Reader:
    def __init__(self, context):
        self.context = context

    async def get(self, request: CustomerWorkflowDeploymentContextRequest):
        assert request.deployment_id == self.context.deployment_id
        return self.context


class _Provider:
    def __init__(self, *, run_id="901", observation=None):
        self.run_id = run_id
        self.observation = observation
        self.dispatched = []

    async def dispatch(self, context):
        self.dispatched.append(context)
        return self.run_id

    async def observe(self, context):
        if self.observation.run_id is not None:
            assert context.external_workflow_run_id == self.observation.run_id
        return self.observation


class _Repository:
    def __init__(self):
        self.lease = None
        self.finished = []

    async def claim(self, context):
        self.lease = DeploymentExecutionLease(
            deployment_id=context.deployment_id,
            project_id=context.project_id,
            environment_id=None,
            generation=context.generation,
            expected_version=context.version,
            operation="workflow",
            attempt=1,
            claim_token=uuid4(),
            started_at=NOW,
            provider_workflow_run_id=context.external_workflow_run_id,
        )
        return self.lease

    async def heartbeat(self, lease):
        return lease == self.lease

    async def finish_customer_workflow(self, lease, result, *, retryable=False):
        assert lease == self.lease
        self.finished.append((result, retryable))
        return True

    async def finish(self, *args, **kwargs):
        raise AssertionError("Customer workflow must publish its own result contract")

    async def recover_due(self, *, cooldown_seconds, limit=100):
        del cooldown_seconds, limit
        return 0


def test_customer_workflow_dispatch_returns_fenced_result_without_hub_persistence():
    context = _context()
    repository = _Repository()
    provider = _Provider()
    job = ExecuteCustomerDeploymentWorkflowJob(repository, provider, _Reader(context))

    result = asyncio.run(job.execute(deployment_id=context.deployment_id, generation=1, version=0))

    assert result is True
    assert provider.dispatched == [context]
    message, retryable = repository.finished[0]
    assert message.status == "queued"
    assert message.run_id == "901"
    assert message.expected_version == context.version
    assert retryable is False


def test_customer_workflow_observation_returns_success_endpoint():
    context = _context(status="verifying", version=4, run_id="902")
    endpoint = DeploymentEndpointContext(url="https://api.example.com", routing_reference="r1")
    observation = ExternalDeploymentObservation.from_provider(
        run_id="902", status="succeeded", endpoint=endpoint, observed_at=NOW
    )
    repository = _Repository()
    job = ExecuteCustomerDeploymentWorkflowJob(
        repository, _Provider(observation=observation), _Reader(context)
    )

    assert asyncio.run(job.execute(deployment_id=context.deployment_id, generation=1, version=4))

    message, _ = repository.finished[0]
    assert message.status == "succeeded"
    assert message.endpoint == endpoint


def test_customer_workflow_rejects_context_for_other_version():
    context = _context(version=2)
    repository = _Repository()
    job = ExecuteCustomerDeploymentWorkflowJob(repository, _Provider(), _Reader(context))

    assert not asyncio.run(
        job.execute(deployment_id=context.deployment_id, generation=1, version=1)
    )
    assert repository.lease is None


def test_missing_workflow_run_fails_after_worker_visibility_window(monkeypatch):
    import worker.jobs.deployments.customer_workflow_execute as execution_module

    class Clock:
        @staticmethod
        def now(_timezone):
            return NOW + timedelta(minutes=11)

    monkeypatch.setattr(execution_module, "datetime", Clock)
    context = _context(status="deploying", version=4, run_id="902")
    observation = ExternalDeploymentObservation.from_provider(
        run_id=None, status="not_found", endpoint=None, observed_at=NOW
    )
    repository = _Repository()
    job = ExecuteCustomerDeploymentWorkflowJob(
        repository, _Provider(observation=observation), _Reader(context)
    )

    assert asyncio.run(job.execute(deployment_id=context.deployment_id, generation=1, version=4))

    message, retryable = repository.finished[0]
    assert message.status == "failed"
    assert message.failure_code == "workflow_run_not_observed"
    assert retryable is False
