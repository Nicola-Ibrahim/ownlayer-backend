"""Map durable onboarding rows to and from the domain aggregate."""

from hub.domain.hosting.blueprint import (
    SUPPORTED_FASTAPI_VPS_POSTGRESQL,
    HostingBlueprintParameters,
)
from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from shared.db.errors import DatabaseFailure
from shared.infra.persistence.hub.onboarding.models import ProjectOnboardingRow


def onboarding_values(onboarding: ProjectOnboarding) -> dict[str, object]:
    blueprint = onboarding.blueprint
    parameters = onboarding.parameters
    return {
        "id": onboarding.id,
        "project_id": onboarding.project_id,
        "organization_id": onboarding.organization_id,
        "stage": onboarding.stage.value,
        "revision": onboarding.revision,
        "source_preparation_id": onboarding.source_preparation_id,
        "source_commit_sha": onboarding.source_commit_sha,
        "blueprint_id": None if blueprint is None else blueprint.id,
        "blueprint_version": None if blueprint is None else blueprint.version,
        "service_id": None if parameters is None else parameters.service_id,
        "development_environment_id": (
            None if parameters is None else parameters.development_environment_id
        ),
        "production_environment_id": (
            None if parameters is None else parameters.production_environment_id
        ),
        "development_server_id": None if parameters is None else parameters.development_server_id,
        "production_server_id": None if parameters is None else parameters.production_server_id,
        "parameters": (
            None
            if parameters is None
            else {
                "development_domain": parameters.development_domain,
                "production_domain": parameters.production_domain,
                "development_host_key_fingerprint": parameters.development_host_key_fingerprint,
                "production_host_key_fingerprint": parameters.production_host_key_fingerprint,
                "service_configuration_revision": parameters.service_configuration_revision,
            }
        ),
        "configuration_pull_request_number": onboarding.configuration_pull_request_number,
        "configuration_branch": onboarding.configuration_branch,
        "configuration_pull_request_url": onboarding.configuration_pull_request_url,
        "configuration_head_commit_sha": onboarding.configuration_head_commit_sha,
        "production_reviewer_ids": list(onboarding.production_reviewer_ids),
        "failure_code": onboarding.failure_code,
        "completed_at": onboarding.completed_at,
        "completion_deployment_id": onboarding.completion_deployment_id,
    }


def onboarding_from_row(row: ProjectOnboardingRow) -> ProjectOnboarding:
    if row.stage == ProjectOnboardingStage.DRAFT.value:
        return ProjectOnboarding.start(
            onboarding_id=row.id,
            project_id=row.project_id,
            organization_id=row.organization_id,
        )
    blueprint = next(
        (
            item
            for item in SUPPORTED_FASTAPI_VPS_POSTGRESQL
            if item.id == row.blueprint_id and item.version == row.blueprint_version
        ),
        None,
    )
    if (
        blueprint is None
        or row.parameters is None
        or row.service_id is None
        or row.development_environment_id is None
        or row.production_environment_id is None
        or row.development_server_id is None
        or row.production_server_id is None
    ):
        raise DatabaseFailure(details={"operation": "reconstruct_project_onboarding"})
    data = row.parameters
    service_configuration_revision = data.get("service_configuration_revision")
    if (
        isinstance(service_configuration_revision, bool)
        or not isinstance(service_configuration_revision, int)
        or service_configuration_revision < 1
    ):
        raise DatabaseFailure(details={"operation": "reconstruct_project_onboarding"})
    parameters = HostingBlueprintParameters(
        service_id=row.service_id,
        development_environment_id=row.development_environment_id,
        production_environment_id=row.production_environment_id,
        development_server_id=row.development_server_id,
        production_server_id=row.production_server_id,
        development_domain=_parameter_string(data, "development_domain"),
        production_domain=_parameter_string(data, "production_domain"),
        development_host_key_fingerprint=_parameter_string(
            data, "development_host_key_fingerprint"
        ),
        production_host_key_fingerprint=_parameter_string(data, "production_host_key_fingerprint"),
        service_configuration_revision=service_configuration_revision,
    )
    return ProjectOnboarding(
        id=row.id,
        project_id=row.project_id,
        organization_id=row.organization_id,
        stage=ProjectOnboardingStage(row.stage),
        revision=row.revision,
        source_preparation_id=getattr(row, "source_preparation_id", None),
        source_commit_sha=getattr(row, "source_commit_sha", None),
        blueprint=blueprint,
        parameters=parameters,
        configuration_pull_request_number=row.configuration_pull_request_number,
        configuration_branch=row.configuration_branch,
        configuration_pull_request_url=row.configuration_pull_request_url,
        configuration_head_commit_sha=row.configuration_head_commit_sha,
        production_reviewer_ids=tuple(getattr(row, "production_reviewer_ids", None) or ()),
        failure_code=getattr(row, "failure_code", None),
        completed_at=row.completed_at,
        completion_deployment_id=row.completion_deployment_id,
    )


def _parameter_string(parameters: dict[str, object], key: str) -> str:
    value = parameters.get(key)
    if not isinstance(value, str):
        raise DatabaseFailure(details={"operation": "reconstruct_project_onboarding"})
    return value
