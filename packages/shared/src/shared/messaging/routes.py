"""Authoritative routing destinations for persisted TaskIQ messages."""

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_RESULT_TOPIC,
    APPLICATION_DEPLOY_TOPIC,
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    CUSTOMER_DEPLOYMENT_RESULT_TOPIC,
    IMAGE_BUILD_CANCEL_TOPIC,
    IMAGE_BUILD_RESULT_TOPIC,
    IMAGE_BUILD_TOPIC,
    IMAGE_BUILD_WORKFLOW_TOPIC,
    PREVIEW_CLEANUP_TOPIC,
    PREVIEW_DEPLOY_TOPIC,
    PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
)
from ownlayer_contracts.hosting import (
    HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
    HOSTING_CONFIGURATION_PUBLISH_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_TOPIC,
    HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
    HOSTING_DELIVERY_DISCONNECT_TOPIC,
)
from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_RESULT_TOPIC,
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_RESULT_TOPIC,
    SERVER_VERIFY_V2_TOPIC,
    TERRAFORM_APPLY_TOPIC,
    TERRAFORM_PLAN_TOPIC,
    TERRAFORM_RESULT_TOPIC,
)
from ownlayer_contracts.resources import RESOURCE_OPERATION_RESULT_TOPIC, RESOURCE_OPERATION_TOPIC
from ownlayer_contracts.source_control import (
    PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC,
    PRIVATE_REPOSITORY_CREATION_TOPIC,
    SOURCE_IMPORT_RESULT_TOPIC,
    SOURCE_IMPORT_TOPIC,
    SOURCE_PREPARATION_RESULT_TOPIC,
    SOURCE_PREPARATION_TOPIC,
)
from ownlayer_contracts.tasks import (
    APPLICATION_DEPLOYMENT_RECOVERY_TASK,
    BUILD_RECOVERY_TASK,
    CLOSED_PULL_REQUEST_PREVIEW_SWEEP_TASK,
    ENVIRONMENT_INSTANCE_EXPIRY_TASK,
    RESOURCE_LEASE_EXPIRY_TASK,
    RESOURCE_OPERATION_RECOVERY_TASK,
    RESOURCE_PROVIDER_RECONCILIATION_TASK,
    SERVER_CONFIGURATION_RECOVERY_TASK,
    SERVER_VERIFICATION_RECOVERY_TASK,
    TERRAFORM_RUN_RECOVERY_TASK,
)
from ownlayer_contracts.worker_requests import (
    ENVIRONMENT_CLEANUP_REQUEST_TOPIC,
    ENVIRONMENT_EXPIRATION_REQUEST_TOPIC,
    PREVIEW_DEPLOYMENT_SCHEDULE_REQUEST_TOPIC,
    RESOURCE_LEASE_EXPIRATION_REQUEST_TOPIC,
    RESOURCE_RECONCILIATION_REQUEST_TOPIC,
)
from shared.messaging.rabbitmq import (
    RESULT_EXCHANGE_NAME,
    TASK_EXCHANGE_NAME,
    RabbitMQSettings,
)


class MessageDestination(StrEnum):
    APPLICATION = "application"
    PROVISIONING = "provisioning"
    BACKEND_RESULTS = "backend_results"


@dataclass(frozen=True, slots=True)
class MessageRoute:
    destination: MessageDestination
    exchange: str
    producer: str


_ROUTES = {
    APPLICATION_DEPLOY_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    APPLICATION_DEPLOY_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    APPLICATION_DEPLOY_WORKFLOW_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    APPLICATION_DEPLOYMENT_RECOVERY_TASK: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "worker"
    ),
    BUILD_RECOVERY_TASK: MessageRoute(MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "worker"),
    CLOSED_PULL_REQUEST_PREVIEW_SWEEP_TASK: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "worker"
    ),
    CUSTOMER_DEPLOYMENT_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    ENVIRONMENT_INSTANCE_EXPIRY_TASK: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "worker"
    ),
    ENVIRONMENT_CLEANUP_REQUEST_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    ENVIRONMENT_EXPIRATION_REQUEST_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    HOSTING_CONFIGURATION_PUBLISH_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    HOSTING_DELIVERY_CONFIGURE_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    HOSTING_DELIVERY_DISCONNECT_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    IMAGE_BUILD_CANCEL_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    IMAGE_BUILD_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    IMAGE_BUILD_TOPIC: MessageRoute(MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"),
    IMAGE_BUILD_WORKFLOW_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    PRIVATE_REPOSITORY_CREATION_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    PREVIEW_CLEANUP_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    PREVIEW_DEPLOYMENT_SCHEDULE_REQUEST_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    PREVIEW_DEPLOY_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    RESOURCE_LEASE_EXPIRY_TASK: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "worker"
    ),
    RESOURCE_LEASE_EXPIRATION_REQUEST_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    RESOURCE_OPERATION_RECOVERY_TASK: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "worker"
    ),
    RESOURCE_OPERATION_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    RESOURCE_OPERATION_TOPIC: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "backend"
    ),
    RESOURCE_PROVIDER_RECONCILIATION_TASK: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "worker"
    ),
    RESOURCE_RECONCILIATION_REQUEST_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    SERVER_CONFIGURE_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    SERVER_CONFIGURE_TOPIC: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "backend"
    ),
    SERVER_VERIFICATION_RECOVERY_TASK: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "worker"
    ),
    SERVER_VERIFY_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    SERVER_VERIFY_V2_TOPIC: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "backend"
    ),
    SERVER_CONFIGURATION_RECOVERY_TASK: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "worker"
    ),
    SOURCE_IMPORT_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    SOURCE_IMPORT_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    SOURCE_PREPARATION_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    SOURCE_PREPARATION_TOPIC: MessageRoute(
        MessageDestination.APPLICATION, TASK_EXCHANGE_NAME, "backend"
    ),
    TERRAFORM_APPLY_TOPIC: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "backend"
    ),
    TERRAFORM_PLAN_TOPIC: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "backend"
    ),
    TERRAFORM_RESULT_TOPIC: MessageRoute(
        MessageDestination.BACKEND_RESULTS, RESULT_EXCHANGE_NAME, "worker"
    ),
    TERRAFORM_RUN_RECOVERY_TASK: MessageRoute(
        MessageDestination.PROVISIONING, TASK_EXCHANGE_NAME, "worker"
    ),
}

MESSAGE_ROUTES = MappingProxyType(_ROUTES)
BACKEND_OUTBOX_TOPICS = frozenset(
    topic for topic, route in _ROUTES.items() if route.producer == "backend"
)
WORKER_OUTBOX_TOPICS = frozenset(
    topic for topic, route in _ROUTES.items() if route.producer == "worker"
)


def route_for(topic: str) -> MessageRoute:
    try:
        return MESSAGE_ROUTES[topic]
    except KeyError as error:
        raise ValueError(f"Unsupported messaging topic: {topic}") from error


def queue_for(topic: str, settings: RabbitMQSettings) -> str:
    return queue_for_destination(route_for(topic).destination, settings)


def queue_for_destination(destination: MessageDestination, settings: RabbitMQSettings) -> str:
    if destination is MessageDestination.APPLICATION:
        return settings.queue_name
    if destination is MessageDestination.PROVISIONING:
        return settings.infrastructure_queue_name
    return settings.result_queue_name


def exchange_for(destination: MessageDestination) -> str:
    exchanges = {
        route.exchange for route in MESSAGE_ROUTES.values() if route.destination is destination
    }
    if len(exchanges) != 1:
        raise RuntimeError(f"Destination {destination} must have exactly one exchange")
    return exchanges.pop()
