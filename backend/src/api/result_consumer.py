"""Consume Worker execution observations and apply them through the Hub Facade."""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast

import aio_pika
from aio_pika import DeliveryMode, Message
from aio_pika.abc import AbstractChannel, AbstractIncomingMessage, AbstractRobustConnection
from dishka import AsyncContainer
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import TaskiqMessage
from taskiq.serializers import JSONSerializer

from api.composition import make_api_container
from backend_core.mediator import Command
from backend_settings import BackendSettings
from hub.application.delivery.deployments.complete_customer_workflow import (
    CompleteCustomerWorkflowDeploymentCommand,
)
from hub.application.delivery.deployments.complete_execution import (
    CompleteDeploymentExecutionCommand,
)
from hub.application.delivery.deployments.schedule_ready_preview import ScheduleReadyPreviewCommand
from hub.application.delivery.image_builds.complete_execution import (
    CompleteImageBuildExecutionCommand,
)
from hub.application.environments.delete_instance import RequestEnvironmentCleanupCommand
from hub.application.environments.expire_instances import ExpireEnvironmentInstancesCommand
from hub.application.hosting.complete_execution import (
    CompleteHostingConfigurationPublicationCommand,
    CompleteHostingDeliveryConfigurationCommand,
    CompleteHostingDeliveryDisconnectionCommand,
)
from hub.application.hosting.complete_production_deployment import (
    CompleteProductionDeploymentCommand,
)
from hub.application.infrastructure.servers.complete_server_configuration import (
    CompleteServerConfigurationCommand,
)
from hub.application.infrastructure.servers.complete_server_verification import (
    CompleteServerVerificationCommand,
)
from hub.application.infrastructure.terraform.complete_terraform_apply import (
    CompleteTerraformApplyCommand,
)
from hub.application.infrastructure.terraform.complete_terraform_plan import (
    CompleteTerraformPlanCommand,
)
from hub.application.resources.complete_resource_operation import CompleteResourceOperationCommand
from hub.application.resources.expire_resource_leases import ExpireResourceLeasesCommand
from hub.application.resources.request_reconciliation import RequestResourceReconciliationCommand
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.complete_external_operation import (
    CompletePrivateRepositoryCreationCommand,
    CompleteSourceImportCommand,
)
from hub.application.source_control.complete_source_preparation import (
    CompleteSourcePreparationCommand,
)
from hub.contracts import HubFacade
from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_RESULT_TOPIC,
    CUSTOMER_DEPLOYMENT_RESULT_TOPIC,
    IMAGE_BUILD_RESULT_TOPIC,
    PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
    CustomerWorkflowDeploymentResultMessage,
    DeploymentExecutionResultMessage,
    ImageBuildExecutionResultMessage,
    ProductionDeploymentCompletedResultMessage,
)
from ownlayer_contracts.hosting import (
    HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
    HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
    HostingConfigurationPublicationResultMessage,
    HostingExecutionResultMessage,
)
from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_RESULT_TOPIC,
    SERVER_VERIFY_RESULT_TOPIC,
    TERRAFORM_RESULT_TOPIC,
    ServerConfigurationResultMessage,
    ServerVerificationResultMessage,
    TerraformExecutionResultMessage,
)
from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_RESULT_TOPIC,
    ResourceExecutionResultMessage,
)
from ownlayer_contracts.source_control import (
    PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC,
    SOURCE_IMPORT_RESULT_TOPIC,
    SOURCE_PREPARATION_RESULT_TOPIC,
    PrivateRepositoryCreationResultMessage,
    SourceImportResultMessage,
    SourcePreparationResultMessage,
)
from ownlayer_contracts.worker_requests import (
    ENVIRONMENT_CLEANUP_REQUEST_TOPIC,
    ENVIRONMENT_EXPIRATION_REQUEST_TOPIC,
    PREVIEW_DEPLOYMENT_SCHEDULE_REQUEST_TOPIC,
    RESOURCE_LEASE_EXPIRATION_REQUEST_TOPIC,
    RESOURCE_RECONCILIATION_REQUEST_TOPIC,
    EnvironmentCleanupRequestMessage,
    EnvironmentExpirationRequestMessage,
    PreviewDeploymentScheduleRequestMessage,
    ResourceLeaseExpirationRequestMessage,
    ResourceReconciliationRequestMessage,
)
from shared.db.errors import DatabaseFailure
from shared.db.settings import DatabaseSettings
from shared.messaging.rabbitmq import RabbitMQSettings
from shared.messaging.routes import MESSAGE_ROUTES, MessageDestination

_LOGGER = logging.getLogger(__name__)
_RETRY_HEADER = "ownlayer-result-retry-count"
_TRANSIENT_HUB_FAILURES = frozenset({"unavailable", "upstream_failure", "internal"})


class InvalidResultDelivery(ValueError):
    """The delivery cannot be interpreted as a valid public result message."""


ExecutionResultMessage = (
    DeploymentExecutionResultMessage
    | CustomerWorkflowDeploymentResultMessage
    | ImageBuildExecutionResultMessage
    | ServerVerificationResultMessage
    | ServerConfigurationResultMessage
    | TerraformExecutionResultMessage
    | ResourceExecutionResultMessage
    | PrivateRepositoryCreationResultMessage
    | SourceImportResultMessage
    | SourcePreparationResultMessage
    | HostingConfigurationPublicationResultMessage
    | HostingExecutionResultMessage
    | ProductionDeploymentCompletedResultMessage
    | ResourceReconciliationRequestMessage
    | ResourceLeaseExpirationRequestMessage
    | EnvironmentExpirationRequestMessage
    | EnvironmentCleanupRequestMessage
    | PreviewDeploymentScheduleRequestMessage
)


def _terraform_result_command(message: ExecutionResultMessage) -> Command[Any]:
    if not isinstance(message, TerraformExecutionResultMessage):
        raise InvalidResultDelivery("Result task name and contract do not match")
    command = (
        CompleteTerraformPlanCommand(message=message)
        if message.stage == "plan"
        else CompleteTerraformApplyCommand(message=message)
    )
    return cast(Command[Any], command)


def _message_command(command_type: type[Any], message: Any) -> Command[Any]:
    constructor = cast(Callable[..., Command[Any]], command_type)
    return constructor(message=message)


type ResultCommandFactory = Callable[[Any], Command[Any]]

_RESULT_COMMANDS: dict[
    tuple[str, type[ExecutionResultMessage]],
    ResultCommandFactory,
] = {
    (IMAGE_BUILD_RESULT_TOPIC, ImageBuildExecutionResultMessage): lambda message: _message_command(
        CompleteImageBuildExecutionCommand, message
    ),
    (
        APPLICATION_DEPLOY_RESULT_TOPIC,
        DeploymentExecutionResultMessage,
    ): lambda message: _message_command(CompleteDeploymentExecutionCommand, message),
    (
        CUSTOMER_DEPLOYMENT_RESULT_TOPIC,
        CustomerWorkflowDeploymentResultMessage,
    ): lambda message: _message_command(CompleteCustomerWorkflowDeploymentCommand, message),
    (SERVER_VERIFY_RESULT_TOPIC, ServerVerificationResultMessage): lambda message: _message_command(
        CompleteServerVerificationCommand, message
    ),
    (
        SERVER_CONFIGURE_RESULT_TOPIC,
        ServerConfigurationResultMessage,
    ): lambda message: _message_command(CompleteServerConfigurationCommand, message),
    (TERRAFORM_RESULT_TOPIC, TerraformExecutionResultMessage): _terraform_result_command,
    (
        RESOURCE_OPERATION_RESULT_TOPIC,
        ResourceExecutionResultMessage,
    ): lambda message: _message_command(CompleteResourceOperationCommand, message),
    (
        PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC,
        PrivateRepositoryCreationResultMessage,
    ): lambda message: _message_command(CompletePrivateRepositoryCreationCommand, message),
    (SOURCE_IMPORT_RESULT_TOPIC, SourceImportResultMessage): lambda message: _message_command(
        CompleteSourceImportCommand, message
    ),
    (
        SOURCE_PREPARATION_RESULT_TOPIC,
        SourcePreparationResultMessage,
    ): lambda message: _message_command(CompleteSourcePreparationCommand, message),
    (
        HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
        HostingConfigurationPublicationResultMessage,
    ): lambda message: CompleteHostingConfigurationPublicationCommand(message=message),
    (
        HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
        HostingExecutionResultMessage,
    ): lambda message: _message_command(CompleteHostingDeliveryConfigurationCommand, message),
    (
        HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
        HostingExecutionResultMessage,
    ): lambda message: _message_command(CompleteHostingDeliveryDisconnectionCommand, message),
    (
        PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
        ProductionDeploymentCompletedResultMessage,
    ): lambda message: _message_command(CompleteProductionDeploymentCommand, message),
    (
        RESOURCE_RECONCILIATION_REQUEST_TOPIC,
        ResourceReconciliationRequestMessage,
    ): lambda message: RequestResourceReconciliationCommand(request=message.request),
    (
        RESOURCE_LEASE_EXPIRATION_REQUEST_TOPIC,
        ResourceLeaseExpirationRequestMessage,
    ): lambda _: ExpireResourceLeasesCommand(),
    (
        ENVIRONMENT_EXPIRATION_REQUEST_TOPIC,
        EnvironmentExpirationRequestMessage,
    ): lambda _: ExpireEnvironmentInstancesCommand(),
    (
        ENVIRONMENT_CLEANUP_REQUEST_TOPIC,
        EnvironmentCleanupRequestMessage,
    ): lambda message: RequestEnvironmentCleanupCommand(
        project_id=message.project_id,
        instance_id=message.environment_id,
    ),
    (
        PREVIEW_DEPLOYMENT_SCHEDULE_REQUEST_TOPIC,
        PreviewDeploymentScheduleRequestMessage,
    ): lambda message: ScheduleReadyPreviewCommand(request=message.request),
}

_RESULT_TOPICS = frozenset(
    topic
    for topic, route in MESSAGE_ROUTES.items()
    if route.destination is MessageDestination.BACKEND_RESULTS
)


def _result_message(body: bytes) -> tuple[TaskiqMessage, ExecutionResultMessage]:
    try:
        task = TaskiqMessage.model_validate(JSONSerializer().loadb(body))
        task.parse_labels()
        if (
            task.task_name
            not in {
                *_RESULT_TOPICS,
            }
            or task.args
        ):
            raise InvalidResultDelivery("Unexpected infrastructure result task envelope")
        values = task.kwargs
        if not isinstance(values, dict):
            raise InvalidResultDelivery("Invalid execution result payload")
        payload = json.dumps(values, separators=(",", ":"))
        message: ExecutionResultMessage
        if task.task_name in {
            RESOURCE_OPERATION_RESULT_TOPIC,
            IMAGE_BUILD_RESULT_TOPIC,
            APPLICATION_DEPLOY_RESULT_TOPIC,
            CUSTOMER_DEPLOYMENT_RESULT_TOPIC,
        }:
            encoded_result = values.get("result")
            if not isinstance(encoded_result, str) or set(values) != {"result"}:
                raise InvalidResultDelivery("Invalid execution result payload")
            if task.task_name == RESOURCE_OPERATION_RESULT_TOPIC:
                message = ResourceExecutionResultMessage.model_validate_json(encoded_result)
            elif task.task_name == IMAGE_BUILD_RESULT_TOPIC:
                message = ImageBuildExecutionResultMessage.model_validate_json(encoded_result)
            elif task.task_name == CUSTOMER_DEPLOYMENT_RESULT_TOPIC:
                message = CustomerWorkflowDeploymentResultMessage.model_validate_json(
                    encoded_result
                )
            else:
                message = DeploymentExecutionResultMessage.model_validate_json(encoded_result)
        elif task.task_name == RESOURCE_RECONCILIATION_REQUEST_TOPIC:
            message = ResourceReconciliationRequestMessage.model_validate_json(payload)
        elif task.task_name == RESOURCE_LEASE_EXPIRATION_REQUEST_TOPIC:
            message = ResourceLeaseExpirationRequestMessage.model_validate_json(payload)
        elif task.task_name == ENVIRONMENT_EXPIRATION_REQUEST_TOPIC:
            message = EnvironmentExpirationRequestMessage.model_validate_json(payload)
        elif task.task_name == ENVIRONMENT_CLEANUP_REQUEST_TOPIC:
            message = EnvironmentCleanupRequestMessage.model_validate_json(payload)
        elif task.task_name == PREVIEW_DEPLOYMENT_SCHEDULE_REQUEST_TOPIC:
            message = PreviewDeploymentScheduleRequestMessage.model_validate_json(payload)
        elif task.task_name == SERVER_VERIFY_RESULT_TOPIC:
            message = ServerVerificationResultMessage.model_validate_json(payload)
        elif task.task_name == SERVER_CONFIGURE_RESULT_TOPIC:
            message = ServerConfigurationResultMessage.model_validate_json(payload)
        elif task.task_name == TERRAFORM_RESULT_TOPIC:
            message = TerraformExecutionResultMessage.model_validate_json(payload)
        elif task.task_name == PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC:
            message = PrivateRepositoryCreationResultMessage.model_validate_json(payload)
        elif task.task_name == SOURCE_IMPORT_RESULT_TOPIC:
            message = SourceImportResultMessage.model_validate_json(payload)
        elif task.task_name == SOURCE_PREPARATION_RESULT_TOPIC:
            message = SourcePreparationResultMessage.model_validate_json(payload)
        elif task.task_name == HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC:
            message = HostingConfigurationPublicationResultMessage.model_validate_json(payload)
        elif task.task_name in {
            HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
            HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
        }:
            message = HostingExecutionResultMessage.model_validate_json(payload)
        elif task.task_name == PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC:
            message = ProductionDeploymentCompletedResultMessage.model_validate_json(payload)
        else:
            raise InvalidResultDelivery("Unexpected execution result topic")
        return task, message
    except InvalidResultDelivery:
        raise
    except (KeyError, TypeError, ValueError, ValidationError) as error:
        raise InvalidResultDelivery("Invalid execution result delivery") from error


def _is_transient_failure(error: Exception) -> bool:
    return isinstance(error, DatabaseFailure) or (
        isinstance(error, HubApplicationError) and error.kind in _TRANSIENT_HUB_FAILURES
    )


async def apply_execution_result(
    task: TaskiqMessage,
    message: ExecutionResultMessage,
    facade: HubFacade,
) -> None:
    """Map a validated topic and payload to one application command."""
    factory = _RESULT_COMMANDS.get((task.task_name, type(message)))
    if factory is None:
        raise InvalidResultDelivery("Result task name and contract do not match")
    result = await facade.execute_internal(factory(message))
    if result.is_fail:
        error = result.failure.error
        if _is_transient_failure(error):
            raise RuntimeError("Backend could not durably apply Worker execution result") from error
        raise InvalidResultDelivery("Backend rejected Worker execution result") from error


async def _retry_or_dead_letter(
    delivery: AbstractIncomingMessage,
    publish_channel: AbstractChannel,
    delay_queue_name: str,
    settings: RabbitMQSettings,
) -> None:
    raw_retries = (delivery.headers or {}).get(_RETRY_HEADER, 0)
    if isinstance(raw_retries, bool) or not isinstance(raw_retries, (int, str)):
        await delivery.reject(requeue=False)
        return
    try:
        retries = int(raw_retries)
    except ValueError:
        await delivery.reject(requeue=False)
        return
    if retries < 0:
        await delivery.reject(requeue=False)
        return
    if retries >= settings.result_retry_limit:
        await delivery.reject(requeue=False)
        return
    headers = dict(delivery.headers)
    headers[_RETRY_HEADER] = retries + 1
    await publish_channel.default_exchange.publish(
        Message(
            body=delivery.body,
            headers=headers,
            delivery_mode=DeliveryMode.PERSISTENT,
            message_id=delivery.message_id,
            correlation_id=delivery.correlation_id,
            content_type=delivery.content_type,
            expiration=timedelta(seconds=settings.result_retry_delay_seconds),
        ),
        routing_key=delay_queue_name,
        mandatory=True,
    )
    await delivery.ack()


async def consume_result_delivery(
    delivery: AbstractIncomingMessage,
    facade: HubFacade,
    publish_channel: AbstractChannel,
    settings: RabbitMQSettings,
) -> None:
    try:
        task, message = _result_message(delivery.body)
    except InvalidResultDelivery:
        _LOGGER.warning("Dead-lettering invalid Worker execution result delivery")
        await delivery.reject(requeue=False)
        return
    try:
        await apply_execution_result(task, message, facade)
    except InvalidResultDelivery:
        _LOGGER.warning("Dead-lettering rejected Worker execution result")
        await delivery.reject(requeue=False)
    except Exception:
        _LOGGER.warning("Retrying Worker execution result after a temporary Backend failure")
        await _retry_or_dead_letter(
            delivery,
            publish_channel,
            f"{settings.result_queue_name}.delay",
            settings,
        )
    else:
        await delivery.ack()


async def run_result_consumer(
    *,
    settings: RabbitMQSettings | None = None,
    container_factory: Callable[..., AsyncContainer] = make_api_container,
) -> None:
    config = settings or RabbitMQSettings()
    backend = BackendSettings()  # type: ignore[call-arg]
    container: AsyncContainer = container_factory(
        backend,
        DatabaseSettings(),  # type: ignore[call-arg]
        include_api_settings=False,
        include_taskiq=False,
    )
    connection: AbstractRobustConnection | None = None
    try:
        await container.get(AsyncEngine)
        if config.result_consumer_amqp_url is None:
            raise RuntimeError(
                "TASKIQ_RESULT_CONSUMER_AMQP_URL is required for the result consumer"
            )
        connection = await aio_pika.connect_robust(
            config.result_consumer_amqp_url.get_secret_value()
        )
        consumer_channel = await connection.channel()
        await consumer_channel.set_qos(prefetch_count=config.prefetch_count)
        publish_channel = await connection.channel(
            publisher_confirms=True,
            on_return_raises=True,
        )
        result_queue = await consumer_channel.get_queue(config.result_queue_name)
        async with result_queue.iterator() as iterator:
            async for delivery in iterator:
                async with container() as request_scope:
                    facade = cast(HubFacade, await request_scope.get(HubFacade))
                    await consume_result_delivery(delivery, facade, publish_channel, config)
    finally:
        if connection is not None:
            await connection.close()
        await container.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_result_consumer())


if __name__ == "__main__":
    main()
