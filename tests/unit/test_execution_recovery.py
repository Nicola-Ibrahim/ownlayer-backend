import asyncio
from datetime import timedelta

from worker.jobs.builds.recovery import RecoverImageBuildExecutionsJob
from worker.jobs.deployments.execution_contracts import RecoverDeploymentOperationsJob


def test_build_recovery_uses_worker_owned_execution_state() -> None:
    class Queue:
        async def recover_due(self, *, cooldown, limit=100):
            assert cooldown == timedelta(seconds=30)
            assert limit == 100
            return 7

    result = asyncio.run(
        RecoverImageBuildExecutionsJob(Queue()).execute(cooldown=timedelta(seconds=30))
    )

    assert result == 7


def test_deployment_recovery_uses_worker_owned_execution_state() -> None:
    class Queue:
        async def recover_due(self, *, cooldown_seconds, limit=100):
            assert cooldown_seconds == 30
            assert limit == 100
            return 2

    result = asyncio.run(RecoverDeploymentOperationsJob(Queue()).execute(cooldown_seconds=30))

    assert result == 2
