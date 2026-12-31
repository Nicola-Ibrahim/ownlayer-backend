"""Consume Worker execution observations and apply them through Backend facades."""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Protocol, cast

import aio_pika
from aio_pika import DeliveryMode, Message
from aio_pika.abc import AbstractChannel, AbstractIncomingMessage, AbstractRobustConnection
from dishka import AsyncContainer
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import TaskiqMessage
from taskiq.serializers import JSONSerializer

from api.composition import make_api_container
from backend_core.result import Result
from backend_settings import BackendSettings
from hub.application.shared.errors import HubApplicationError
from hub.delivery_execution_contracts import DeliveryExecution
from hub.hosting_execution_contracts import HostingExecution
from hub.resource_execution_contracts import ResourceExecution
from hub.server_verification_contracts import ServerVerificationExecution
from hub.source_control_execution_contracts import SourceControlExecution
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
from shared.db.errors import DatabaseFailure
from shared.db.settings import DatabaseSettings
from shared.messaging.rabbitmq import RabbitMQSettings, declare_result_topology

_LOGGER = logging.getLogger(__name__)
_RETRY_HEADER = "ownlayer-result-retry-count"
_TRANSIENT_HUB_FAILURES = frozenset({"unavailable", "upstream_failure", "internal"})


class InvalidResultDelivery(ValueError):
    """The delivery cannot be interpreted as a valid public result message."""


class ResultExecution(Protocol):
    async def apply_deployment_execution_result(
        self, message: DeploymentExecutionResultMessage
    ) -> Result[None]: ...

    async def apply_customer_workflow_deployment_result(
        self, message: CustomerWorkflowDeploymentResultMessage
    ) -> Result[None]: ...

    async def apply_image_build_execution_result(
        self, message: ImageBuildExecutionResultMessage
    ) -> Result[None]: ...

    async def apply_server_verification_result(
        self, message: ServerVerificationResultMessage
    ) -> Result[None]: ...

    async def apply_server_configuration_result(
        self, message: ServerConfigurationResultMessage
    ) -> Result[None]: ...

    async def apply_terraform_execution_result(
        self, message: TerraformExecutionResultMessage
    ) -> Result[None]: ...

    async def apply_resource_execution_result(
        self, message: ResourceExecutionResultMessage
    ) -> Result[None]: ...

    async def apply_private_repository_creation_result(
        self, message: PrivateRepositoryCreationResultMessage
    ) -> Result[None]: ...

    async def apply_source_import_result(
        self, message: SourceImportResultMessage
    ) -> Result[None]: ...

    async def apply_source_preparation_result(
        self, message: SourcePreparationResultMessage
    ) -> Result[None]: ...

    async def apply_hosting_configuration_publication_result(
        self, message: HostingConfigurationPublicationResultMessage
    ) -> Result[None]: ...

    async def apply_hosting_delivery_configuration_result(
        self, message: HostingExecutionResultMessage
    ) -> Result[None]: ...

    async def apply_hosting_delivery_disconnection_result(
        self, message: HostingExecutionResultMessage
    ) -> Result[None]: ...

    async def apply_production_deployment_completed_result(
        self, message: ProductionDeploymentCompletedResultMessage
    ) -> Result[None]: ...


class ScopedServerVerificationExecution:
    """Resolve application execution within a fresh Backend scope per delivery."""

    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    async def apply_deployment_execution_result(
        self, message: DeploymentExecutionResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(DeliveryExecution, await request_scope.get(DeliveryExecution))
            return await execution.apply_deployment_execution_result(message)

    async def apply_image_build_execution_result(
        self, message: ImageBuildExecutionResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(DeliveryExecution, await request_scope.get(DeliveryExecution))
            return await execution.apply_image_build_execution_result(message)

    async def apply_customer_workflow_deployment_result(
        self, message: CustomerWorkflowDeploymentResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(DeliveryExecution, await request_scope.get(DeliveryExecution))
            return await execution.apply_customer_workflow_deployment_result(message)

    async def apply_server_verification_result(
        self, message: ServerVerificationResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(
                ServerVerificationExecution,
                await request_scope.get(ServerVerificationExecution),
            )
            return await execution.apply_server_verification_result(message)

    async def apply_server_configuration_result(
        self, message: ServerConfigurationResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(
                ServerVerificationExecution,
                await request_scope.get(ServerVerificationExecution),
            )
            return await execution.apply_server_configuration_result(message)

    async def apply_terraform_execution_result(
        self, message: TerraformExecutionResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(
                ServerVerificationExecution,
                await request_scope.get(ServerVerificationExecution),
            )
            return await execution.apply_terraform_execution_result(message)

    async def apply_resource_execution_result(
        self, message: ResourceExecutionResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(ResourceExecution, await request_scope.get(ResourceExecution))
            return await execution.apply_resource_execution_result(message)

    async def apply_private_repository_creation_result(
        self, message: PrivateRepositoryCreationResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(
                SourceControlExecution, await request_scope.get(SourceControlExecution)
            )
            return await execution.apply_private_repository_creation_result(message)

    async def apply_source_import_result(self, message: SourceImportResultMessage) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(
                SourceControlExecution, await request_scope.get(SourceControlExecution)
            )
            return await execution.apply_source_import_result(message)

    async def apply_source_preparation_result(
        self, message: SourcePreparationResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(
                SourceControlExecution, await request_scope.get(SourceControlExecution)
            )
            return await execution.apply_source_preparation_result(message)

    async def apply_hosting_configuration_publication_result(
        self, message: HostingConfigurationPublicationResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(HostingExecution, await request_scope.get(HostingExecution))
            return await execution.apply_hosting_configuration_publication_result(message)

    async def apply_hosting_delivery_configuration_result(
        self, message: HostingExecutionResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(HostingExecution, await request_scope.get(HostingExecution))
            return await execution.apply_hosting_delivery_configuration_result(message)

    async def apply_hosting_delivery_disconnection_result(
        self, message: HostingExecutionResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(HostingExecution, await request_scope.get(HostingExecution))
            return await execution.apply_hosting_delivery_disconnection_result(message)

    async def apply_production_deployment_completed_result(
        self, message: ProductionDeploymentCompletedResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(HostingExecution, await request_scope.get(HostingExecution))
            return await execution.apply_production_deployment_completed_result(message)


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
)

_RESULT_TOPICS = frozenset(
    {
        APPLICATION_DEPLOY_RESULT_TOPIC,
        CUSTOMER_DEPLOYMENT_RESULT_TOPIC,
        IMAGE_BUILD_RESULT_TOPIC,
        SERVER_VERIFY_RESULT_TOPIC,
        SERVER_CONFIGURE_RESULT_TOPIC,
        TERRAFORM_RESULT_TOPIC,
        RESOURCE_OPERATION_RESULT_TOPIC,
        PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC,
        SOURCE_IMPORT_RESULT_TOPIC,
        SOURCE_PREPARATION_RESULT_TOPIC,
        HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
        HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
        HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
        PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
    }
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


async def apply_server_verification_result(
    task: TaskiqMessage,
    message: ExecutionResultMessage,
    execution: ResultExecution,
) -> None:
    """Apply a validated result through the existing Hub application boundary."""
    if task.task_name == IMAGE_BUILD_RESULT_TOPIC and isinstance(
        message, ImageBuildExecutionResultMessage
    ):
        result = await execution.apply_image_build_execution_result(message)
    elif task.task_name == APPLICATION_DEPLOY_RESULT_TOPIC and isinstance(
        message, DeploymentExecutionResultMessage
    ):
        result = await execution.apply_deployment_execution_result(message)
    elif task.task_name == CUSTOMER_DEPLOYMENT_RESULT_TOPIC and isinstance(
        message, CustomerWorkflowDeploymentResultMessage
    ):
        result = await execution.apply_customer_workflow_deployment_result(message)
    elif task.task_name == SERVER_VERIFY_RESULT_TOPIC and isinstance(
        message, ServerVerificationResultMessage
    ):
        result = await execution.apply_server_verification_result(message)
    elif task.task_name == SERVER_CONFIGURE_RESULT_TOPIC and isinstance(
        message, ServerConfigurationResultMessage
    ):
        result = await execution.apply_server_configuration_result(message)
    elif task.task_name == TERRAFORM_RESULT_TOPIC and isinstance(
        message, TerraformExecutionResultMessage
    ):
        result = await execution.apply_terraform_execution_result(message)
    elif task.task_name == RESOURCE_OPERATION_RESULT_TOPIC and isinstance(
        message, ResourceExecutionResultMessage
    ):
        result = await execution.apply_resource_execution_result(message)
    elif task.task_name == PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC and isinstance(
        message, PrivateRepositoryCreationResultMessage
    ):
        result = await execution.apply_private_repository_creation_result(message)
    elif task.task_name == SOURCE_IMPORT_RESULT_TOPIC and isinstance(
        message, SourceImportResultMessage
    ):
        result = await execution.apply_source_import_result(message)
    elif task.task_name == SOURCE_PREPARATION_RESULT_TOPIC and isinstance(
        message, SourcePreparationResultMessage
    ):
        result = await execution.apply_source_preparation_result(message)
    elif task.task_name == HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC and isinstance(
        message, HostingConfigurationPublicationResultMessage
    ):
        result = await execution.apply_hosting_configuration_publication_result(message)
    elif task.task_name == HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC and isinstance(
        message, HostingExecutionResultMessage
    ):
        result = await execution.apply_hosting_delivery_configuration_result(message)
    elif task.task_name == HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC and isinstance(
        message, HostingExecutionResultMessage
    ):
        result = await execution.apply_hosting_delivery_disconnection_result(message)
    elif task.task_name == PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC and isinstance(
        message, ProductionDeploymentCompletedResultMessage
    ):
        result = await execution.apply_production_deployment_completed_result(message)
    else:
        raise InvalidResultDelivery("Result task name and contract do not match")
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
    execution: ResultExecution,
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
        await apply_server_verification_result(task, message, execution)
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
        execution = ScopedServerVerificationExecution(container)
        connection = await aio_pika.connect_robust(config.result_consumer_url.get_secret_value())
        consumer_channel = await connection.channel()
        await consumer_channel.set_qos(prefetch_count=config.prefetch_count)
        publish_channel = await connection.channel(
            publisher_confirms=True,
            on_return_raises=True,
        )
        result_queue, _delay_queue = await declare_result_topology(consumer_channel, config)
        async with result_queue.iterator() as iterator:
            async for delivery in iterator:
                await consume_result_delivery(delivery, execution, publish_channel, config)
    finally:
        if connection is not None:
            await connection.close()
        await container.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_result_consumer())


if __name__ == "__main__":
    main()
