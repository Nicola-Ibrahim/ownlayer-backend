import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

from pydantic import SecretStr

from ownlayer_contracts.hosting import (
    HostingDeliveryConfigurationExecutionContext,
    HostingDeliveryEnvironmentContext,
    HostingDeliveryServerContext,
    configure_hosting_delivery,
)
from ownlayer_contracts.infrastructure import HostingServerCredentialContext
from worker.errors import WorkerFailure
from worker.jobs.hosting.configure_delivery import ConfigureHostingDeliveryJob
from worker.jobs.hosting.contracts import (
    HostingExecutionContextReader,
    HostingServerCredentialContextReader,
)
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubDeploymentProvider


def _context() -> HostingDeliveryConfigurationExecutionContext:
    project_id, development_id, production_id = uuid4(), uuid4(), uuid4()
    return HostingDeliveryConfigurationExecutionContext(
        project_id=project_id,
        revision=8,
        repository_slug="customer/api",
        installation_id=456,
        environments=(
            HostingDeliveryEnvironmentContext(
                environment_id=development_id,
                server_id=development_id,
                name="development",
                domain="dev.example.com",
                ssh_username="deploy",
            ),
            HostingDeliveryEnvironmentContext(
                environment_id=production_id,
                server_id=production_id,
                name="production",
                domain="app.example.com",
                required_reviewer_ids=(1234,),
                ssh_username="deploy",
            ),
        ),
        servers=(
            HostingDeliveryServerContext(
                server_id=development_id,
                server_version=3,
                verified=True,
                configuration_succeeded=True,
            ),
            HostingDeliveryServerContext(
                server_id=production_id,
                server_version=5,
                verified=True,
                configuration_succeeded=True,
            ),
        ),
    )


def test_hosting_delivery_recovers_after_partial_external_configuration():
    context = _context()
    reader = AsyncMock(spec=HostingExecutionContextReader)
    reader.load_delivery_configuration.return_value = context
    credentials = AsyncMock(spec=HostingServerCredentialContextReader)

    async def get_credentials(request):
        return HostingServerCredentialContext(
            project_id=request.project_id,
            onboarding_revision=request.onboarding_revision,
            server_id=request.server_id,
            expected_server_version=request.expected_server_version,
            hostname=f"{request.server_id}.example.net",
            port=22,
            username="deploy",
            host_key_fingerprint="SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            private_key=SecretStr("-----BEGIN OPENSSH PRIVATE KEY-----\nfixture\n"),
        )

    credentials.get.side_effect = get_credentials
    provider = AsyncMock(spec=GitHubDeploymentProvider)
    provider.configure_deployment_environment.side_effect = [
        None,
        WorkerFailure("github_unavailable", "GitHub timed out", kind="upstream_failure"),
        None,
        None,
    ]
    recovery = AsyncMock(spec=OutboxRecovery)
    worker = ConfigureHostingDeliveryJob(reader, provider, credentials, recovery)

    first = asyncio.run(worker.execute(context.project_id, context.revision))
    assert first is False
    recovery.rearm.assert_awaited_once_with(
        (configure_hosting_delivery(context.project_id, context.revision),),
        cooldown=timedelta(seconds=30),
    )
    recovery.enqueue.assert_not_awaited()

    second = asyncio.run(worker.execute(context.project_id, context.revision))
    assert second is True
    recovery.enqueue.assert_awaited_once()
    assert provider.configure_deployment_environment.await_count == 4
    calls = provider.configure_deployment_environment.await_args_list
    assert all(call.args[0] == GitHubInstallation(456) for call in calls)
    assert [call.args[2].name for call in calls] == [
        "development",
        "production",
        "development",
        "production",
    ]
