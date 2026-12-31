"""Versioned build, deployment and preview execution messages."""

from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ownlayer_contracts import ExecutionMessage

IMAGE_BUILD_TOPIC = "image.build.v1"
IMAGE_BUILD_WORKFLOW_TOPIC = "image.build.workflow.v1"
IMAGE_BUILD_CANCEL_TOPIC = "image.build.cancel.v1"
APPLICATION_DEPLOY_TOPIC = "application.deploy.v1"
APPLICATION_DEPLOY_WORKFLOW_TOPIC = "application.deploy.workflow.v1"
PREVIEW_DEPLOY_TOPIC = "preview.deploy.v1"
PREVIEW_CLEANUP_TOPIC = "preview.cleanup.v1"
PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC = (
    "onboarding.production-deployment.completed.result.v1"
)


class ProductionDeploymentCompletedResultMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    deployment_id: UUID
    environment_id: UUID
    generation: int = Field(ge=1)
    completed_at: datetime

    @field_validator("completed_at")
    @classmethod
    def timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Result timestamp must include a timezone")
        return value


def production_deployment_completed(
    *,
    project_id: UUID,
    deployment_id: UUID,
    environment_id: UUID,
    generation: int,
    completed_at: datetime,
) -> ExecutionMessage:
    return ExecutionMessage(
        topic=PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:production-deployment-completed:{deployment_id}:{generation}",
        ),
        payload={
            "project_id": str(project_id),
            "deployment_id": str(deployment_id),
            "environment_id": str(environment_id),
            "generation": generation,
            "completed_at": completed_at.isoformat(),
        },
    )


def image_build(build_id: UUID, generation: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=IMAGE_BUILD_TOPIC,
        message_id=uuid5(NAMESPACE_URL, f"developers-hub:build:{build_id}:{generation}"),
        payload={"build_id": str(build_id), "generation": generation},
    )


def workflow_image_build(
    build_id: UUID, generation: int, *, version: int | None = None
) -> ExecutionMessage:
    message_id = (
        uuid5(
            NAMESPACE_URL,
            f"developers-hub:customer-build-observation:{build_id}:{generation}:{version}",
        )
        if version is not None
        else uuid5(NAMESPACE_URL, f"developers-hub:build:{build_id}:{generation}")
    )
    payload: dict[str, object] = {"build_id": str(build_id), "generation": generation}
    if version is not None:
        payload["version"] = version
    return ExecutionMessage(IMAGE_BUILD_WORKFLOW_TOPIC, message_id, payload)


def cancel_workflow_image_build(build_id: UUID, generation: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=IMAGE_BUILD_CANCEL_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL, f"developers-hub:customer-build-cancel:{build_id}:{generation}"
        ),
        payload={"build_id": str(build_id), "generation": generation},
    )


def application_deploy(deployment_id: UUID, generation: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=APPLICATION_DEPLOY_TOPIC,
        message_id=uuid5(NAMESPACE_URL, f"developers-hub:deployment:{deployment_id}:{generation}"),
        payload={"deployment_id": str(deployment_id), "generation": generation},
    )


def workflow_application_deploy(
    deployment_id: UUID, generation: int, *, version: int | None = None
) -> ExecutionMessage:
    message_id = (
        uuid5(
            NAMESPACE_URL,
            f"developers-hub:customer-deployment-observation:{deployment_id}:{generation}:{version}",
        )
        if version is not None
        else uuid5(NAMESPACE_URL, f"developers-hub:deployment:{deployment_id}:{generation}")
    )
    payload: dict[str, object] = {
        "deployment_id": str(deployment_id),
        "generation": generation,
    }
    if version is not None:
        payload["version"] = version
    return ExecutionMessage(APPLICATION_DEPLOY_WORKFLOW_TOPIC, message_id, payload)


def preview_deploy(project_id: UUID, environment_id: UUID, build_id: UUID) -> ExecutionMessage:
    return ExecutionMessage(
        topic=PREVIEW_DEPLOY_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:preview-deployment:{environment_id}:{build_id}",
        ),
        payload={
            "project_id": str(project_id),
            "environment_id": str(environment_id),
            "build_id": str(build_id),
        },
    )


def cleanup_pull_request_preview(
    provider_repository_id: str, pull_request_number: int, delivery_id: UUID
) -> ExecutionMessage:
    return ExecutionMessage(
        topic=PREVIEW_CLEANUP_TOPIC,
        message_id=delivery_id,
        payload={
            "provider_repository_id": provider_repository_id,
            "pull_request_number": pull_request_number,
        },
    )
