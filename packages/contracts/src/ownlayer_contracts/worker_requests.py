"""Durable Worker requests for Hub-owned lifecycle decisions."""

from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict

from ownlayer_contracts import ExecutionMessage
from ownlayer_contracts.delivery import PreviewDeploymentScheduleRequest
from ownlayer_contracts.resources import ResourceReconciliationRequest

RESOURCE_RECONCILIATION_REQUEST_TOPIC = "resource.provider.reconcile.request.v1"
RESOURCE_LEASE_EXPIRATION_REQUEST_TOPIC = "resource.lease.expire.request.v1"
ENVIRONMENT_EXPIRATION_REQUEST_TOPIC = "environment.expire.request.v1"
ENVIRONMENT_CLEANUP_REQUEST_TOPIC = "environment.cleanup.request.v1"
PREVIEW_DEPLOYMENT_SCHEDULE_REQUEST_TOPIC = "preview.deployment.schedule.request.v1"


class ResourceReconciliationRequestMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    request: ResourceReconciliationRequest
    request_id: UUID


class ResourceLeaseExpirationRequestMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    request_id: UUID


class EnvironmentExpirationRequestMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    request_id: UUID


class EnvironmentCleanupRequestMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    environment_id: UUID


class PreviewDeploymentScheduleRequestMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    request: PreviewDeploymentScheduleRequest


def resource_reconciliation_request(
    message: ResourceReconciliationRequestMessage,
) -> ExecutionMessage:
    return _request_message(
        RESOURCE_RECONCILIATION_REQUEST_TOPIC,
        f"resource-reconciliation:{message.request_id}",
        message,
    )


def resource_lease_expiration_request(request_id: UUID) -> ExecutionMessage:
    message = ResourceLeaseExpirationRequestMessage(request_id=request_id)
    return _request_message(
        RESOURCE_LEASE_EXPIRATION_REQUEST_TOPIC,
        f"resource-lease-expiration:{request_id}",
        message,
    )


def environment_expiration_request(request_id: UUID) -> ExecutionMessage:
    message = EnvironmentExpirationRequestMessage(request_id=request_id)
    return _request_message(
        ENVIRONMENT_EXPIRATION_REQUEST_TOPIC,
        f"environment-expiration:{request_id}",
        message,
    )


def environment_cleanup_request(
    message: EnvironmentCleanupRequestMessage,
) -> ExecutionMessage:
    return _request_message(
        ENVIRONMENT_CLEANUP_REQUEST_TOPIC,
        f"environment-cleanup:{message.project_id}:{message.environment_id}",
        message,
    )


def preview_deployment_schedule_request(
    message: PreviewDeploymentScheduleRequestMessage,
) -> ExecutionMessage:
    return _request_message(
        PREVIEW_DEPLOYMENT_SCHEDULE_REQUEST_TOPIC,
        "preview-deployment:"
        + ":".join(
            str(value)
            for value in (
                message.request.project_id,
                message.request.environment_id,
                message.request.build_id,
            )
        ),
        message,
    )


def _request_message(topic: str, identity: str, message: BaseModel) -> ExecutionMessage:
    return ExecutionMessage(
        topic=topic,
        message_id=uuid5(NAMESPACE_URL, f"ownlayer:{topic}:{identity}"),
        payload={"request": message.model_dump_json()},
    )
