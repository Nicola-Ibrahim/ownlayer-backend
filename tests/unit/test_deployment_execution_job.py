"""Worker deployment execution reports only observations confirmed by its lease."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from ownlayer_contracts.delivery import (
    DeploymentEndpointContext,
    DeploymentRuntimeContext,
)
from worker.jobs.deployments.contracts import (
    DeploymentProviderFailure,
    DeploymentRuntimeEnvironment,
)
from worker.jobs.deployments.execute import ExecuteDeploymentOperationJob
from worker.jobs.deployments.execution_contracts import DeploymentExecutionLease

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)


def context(status: str = "deploying") -> DeploymentRuntimeContext:
    endpoint = (
        DeploymentEndpointContext(url="https://service.example.test", routing_reference="r1")
        if status == "verifying"
        else None
    )
    return DeploymentRuntimeContext(
        deployment_id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        repository_id=uuid4(),
        build_id=uuid4(),
        generation=2,
        version=4,
        attempt=1,
        status=status,
        target_id="docker-prod",
        image_registry="registry.example.test",
        image_repository="project/service",
        image_digest="sha256:" + "a" * 64,
        source_commit_sha="b" * 40,
        configuration_digest="c" * 64,
        service_name="service",
        port=8000,
        cpu_millis=500,
        memory_bytes=536870912,
        health_path="/health",
        health_timeout_seconds=30,
        endpoint=endpoint,
        variables=(),
    )


class Runtime:
    def __init__(self, value: DeploymentRuntimeContext) -> None:
        self.value = value

    async def resolve(self, *, deployment_id, generation):
        assert self.value.deployment_id == deployment_id
        assert self.value.generation == generation
        return DeploymentRuntimeEnvironment((), execution_context=self.value)


class Repository:
    def __init__(self, *, finish_result: bool = True) -> None:
        self.finish_result = finish_result
        self.lease = None
        self.finished = None

    async def claim(self, execution_context):
        self.lease = DeploymentExecutionLease(
            deployment_id=execution_context.deployment_id,
            project_id=execution_context.project_id,
            environment_id=execution_context.environment_id,
            generation=execution_context.generation,
            expected_version=execution_context.version,
            operation=execution_context.status,
            attempt=execution_context.attempt + 1,
            claim_token=uuid4(),
            started_at=NOW,
        )
        return self.lease

    async def heartbeat(self, lease):
        assert lease is self.lease
        return True

    async def finish(self, lease, **observation):
        assert lease is self.lease
        self.finished = observation
        return self.finish_result


class Provider:
    def __init__(self, *, healthy: bool = True, absent: bool = True) -> None:
        self.healthy_result = healthy
        self.absent_result = absent
        self.calls = []

    async def deploy(self, execution_context, runtime_environment):
        self.calls.append("deploy")
        return DeploymentEndpointContext(url="https://service.example.test", routing_reference="r1")

    async def healthy(self, execution_context):
        self.calls.append("healthy")
        return self.healthy_result

    async def retire_superseded(self, execution_context):
        self.calls.append("retire")
        return True

    async def delete(self, execution_context):
        self.calls.append("delete")
        return self.absent_result

    async def logs(self, execution_context):
        return "ok"


def test_deploy_operation_publishes_endpoint_only_when_fenced_finish_succeeds():
    async def scenario():
        execution_context = context()
        repository = Repository(finish_result=False)
        provider = Provider()
        job = ExecuteDeploymentOperationJob(repository, provider, Runtime(execution_context))

        processed = await job.execute(
            deployment_id=execution_context.deployment_id,
            generation=execution_context.generation,
        )

        assert not processed
        assert provider.calls == ["deploy"]
        assert repository.finished is not None
        assert repository.finished["outcome"] == "succeeded"
        assert repository.finished["endpoint"].url == "https://service.example.test"

    asyncio.run(scenario())


def test_health_and_delete_operations_return_only_their_typed_observation():
    async def scenario():
        verifying = context("verifying")
        verify_repo = Repository()
        verify_provider = Provider(healthy=False)
        verify_job = ExecuteDeploymentOperationJob(verify_repo, verify_provider, Runtime(verifying))
        assert await verify_job.execute(
            deployment_id=verifying.deployment_id, generation=verifying.generation
        )
        assert verify_repo.finished == {
            "outcome": "succeeded",
            "healthy": False,
            "log_content": "ok",
        }

        deleting = context("deleting")
        delete_repo = Repository()
        delete_provider = Provider(absent=False)
        delete_job = ExecuteDeploymentOperationJob(delete_repo, delete_provider, Runtime(deleting))
        assert await delete_job.execute(
            deployment_id=deleting.deployment_id, generation=deleting.generation
        )
        assert delete_repo.finished == {"outcome": "succeeded", "provider_absent": False}

    asyncio.run(scenario())


def test_retryable_provider_failure_uses_repository_retry_and_returns_its_fence_result():
    async def scenario():
        execution_context = context()
        repository = Repository(finish_result=False)

        class FailingProvider(Provider):
            async def deploy(self, execution_context, runtime_environment):
                raise DeploymentProviderFailure("registry_unavailable", retryable=True)

        job = ExecuteDeploymentOperationJob(
            repository, FailingProvider(), Runtime(execution_context)
        )
        assert not await job.execute(
            deployment_id=execution_context.deployment_id,
            generation=execution_context.generation,
        )
        assert repository.finished == {
            "outcome": "failed",
            "failure_code": "registry_unavailable",
            "retryable": True,
        }

    asyncio.run(scenario())
