import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from hub.application.hosting.complete_execution import (
    CompleteHostingConfigurationPublicationCommand,
    CompleteHostingConfigurationPublicationHandler,
)
from hub.application.hosting.complete_production_deployment import (
    CompleteProductionDeploymentCommand,
    CompleteProductionDeploymentHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.hosting.blueprint import FASTAPI_VPS_POSTGRESQL, HostingBlueprintParameters
from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from ownlayer_contracts.delivery import ProductionDeploymentCompletedResultMessage
from ownlayer_contracts.hosting import HostingConfigurationPublicationResultMessage


class Onboardings:
    def __init__(self, onboarding):
        self.onboarding = onboarding

    async def get_for_update(self, *, project_id):
        return self.onboarding if self.onboarding.project_id == project_id else None

    async def save(self, onboarding, *, expected_revision):
        if self.onboarding.revision != expected_revision:
            return False
        self.onboarding = onboarding
        return True


def _publishing_onboarding():
    project_id, organization_id = uuid4(), uuid4()
    onboarding = ProjectOnboarding.start(
        onboarding_id=uuid4(), project_id=project_id, organization_id=organization_id
    )
    parameters = HostingBlueprintParameters(
        service_id=uuid4(),
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="app.example.com",
        development_host_key_fingerprint="SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        production_host_key_fingerprint="SHA256:BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
    )
    return onboarding.select_blueprint(
        blueprint=FASTAPI_VPS_POSTGRESQL, parameters=parameters
    ).begin_configuration_publication()


def _publication_result(onboarding):
    return HostingConfigurationPublicationResultMessage(
        project_id=onboarding.project_id,
        revision=onboarding.revision,
        outcome="succeeded",
        occurred_at=datetime.now(UTC),
        pull_request_number=23,
        branch="ownlayer/config-test",
        pull_request_url="https://github.com/customer/api/pull/23",
        head_commit_sha="a" * 40,
    )


def test_hosting_publication_result_is_idempotent_after_backend_applies_it():
    onboardings = Onboardings(_publishing_onboarding())
    result = _publication_result(onboardings.onboarding)
    handler = CompleteHostingConfigurationPublicationHandler(onboardings)
    command = CompleteHostingConfigurationPublicationCommand(message=result)

    asyncio.run(handler.execute(command))
    transitioned = onboardings.onboarding
    asyncio.run(handler.execute(command))

    assert onboardings.onboarding is transitioned
    assert transitioned.stage is ProjectOnboardingStage.CONFIGURATION_PROPOSED
    assert transitioned.configuration_head_commit_sha == result.head_commit_sha


def test_hosting_publication_result_rejects_stale_revision():
    onboardings = Onboardings(_publishing_onboarding())
    result = _publication_result(onboardings.onboarding)
    handler = CompleteHostingConfigurationPublicationHandler(onboardings)
    other_result = result.model_copy(
        update={
            "pull_request_number": 24,
            "branch": "ownlayer/config-other",
            "pull_request_url": "https://github.com/customer/api/pull/24",
            "head_commit_sha": "b" * 40,
        }
    )
    asyncio.run(
        handler.execute(CompleteHostingConfigurationPublicationCommand(message=other_result))
    )

    with pytest.raises(HubApplicationError, match="no longer matches"):
        asyncio.run(handler.execute(CompleteHostingConfigurationPublicationCommand(message=result)))


def test_hosting_publication_failure_result_is_applied_by_backend():
    onboardings = Onboardings(_publishing_onboarding())
    result = HostingConfigurationPublicationResultMessage(
        project_id=onboardings.onboarding.project_id,
        revision=onboardings.onboarding.revision,
        outcome="failed",
        occurred_at=datetime.now(UTC),
        error_code="repository_name_conflict",
    )

    asyncio.run(
        CompleteHostingConfigurationPublicationHandler(onboardings).execute(
            CompleteHostingConfigurationPublicationCommand(message=result)
        )
    )

    assert onboardings.onboarding.stage is ProjectOnboardingStage.CONFIGURATION_PUBLICATION_FAILED
    assert onboardings.onboarding.failure_code == result.error_code


def test_production_deployment_result_completes_onboarding_in_backend():
    onboarding = _publishing_onboarding()
    onboarding = (
        onboarding.propose_configuration(
            pull_request_number=23,
            branch="ownlayer/config-test",
            pull_request_url="https://github.com/customer/api/pull/23",
            head_commit_sha="a" * 40,
        )
        .accept_merged_configuration(
            pull_request_number=23,
            branch="ownlayer/config-test",
            head_commit_sha="b" * 40,
            merged=True,
            approved_review_count=1,
        )
        .begin_delivery_configuration(production_reviewer_ids=(11,))
        .complete_delivery_configuration()
    )
    onboardings = Onboardings(onboarding)
    result = ProductionDeploymentCompletedResultMessage(
        project_id=onboarding.project_id,
        deployment_id=uuid4(),
        environment_id=onboarding.parameters.production_environment_id,
        generation=2,
        completed_at=datetime.now(UTC),
    )
    handler = CompleteProductionDeploymentHandler(onboardings)
    command = CompleteProductionDeploymentCommand(message=result)

    asyncio.run(handler.execute(command))
    completed = onboardings.onboarding
    asyncio.run(handler.execute(command))

    assert onboardings.onboarding is completed
    assert completed.completed_at == result.completed_at
    assert completed.completion_deployment_id == result.deployment_id
