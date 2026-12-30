"""Versioned build, deployment and preview execution messages."""

from uuid import NAMESPACE_URL, UUID, uuid5

from ownlayer_contracts import ExecutionMessage

IMAGE_BUILD_TOPIC = "image.build.v1"
IMAGE_BUILD_WORKFLOW_TOPIC = "image.build.workflow.v1"
IMAGE_BUILD_CANCEL_TOPIC = "image.build.cancel.v1"
APPLICATION_DEPLOY_TOPIC = "application.deploy.v1"
APPLICATION_DEPLOY_WORKFLOW_TOPIC = "application.deploy.workflow.v1"
PREVIEW_DEPLOY_TOPIC = "preview.deploy.v1"
PREVIEW_CLEANUP_TOPIC = "preview.cleanup.v1"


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
    payload: dict[str, str | int] = {"build_id": str(build_id), "generation": generation}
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
    payload: dict[str, str | int] = {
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
