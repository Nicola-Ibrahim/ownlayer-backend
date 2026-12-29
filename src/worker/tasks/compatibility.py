"""Temporary task aliases for durable messages created before v1 topic names."""

from hub.messages.delivery import (
    APPLICATION_DEPLOY_TOPIC,
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    HOSTING_CONFIGURATION_PUBLISH_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_TOPIC,
    HOSTING_DELIVERY_DISCONNECT_TOPIC,
    IMAGE_BUILD_CANCEL_TOPIC,
    IMAGE_BUILD_TOPIC,
    IMAGE_BUILD_WORKFLOW_TOPIC,
    PREVIEW_CLEANUP_TOPIC,
    PREVIEW_DEPLOY_TOPIC,
)
from hub.messages.infrastructure import (
    RESOURCE_OPERATION_TOPIC,
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_TOPIC,
    TERRAFORM_APPLY_TOPIC,
    TERRAFORM_PLAN_TOPIC,
)
from hub.messages.source_control import (
    PRIVATE_REPOSITORY_CREATION_TOPIC,
    SOURCE_IMPORT_TOPIC,
    SOURCE_PREPARATION_TOPIC,
)
from worker.brokers import application_broker, infrastructure_broker
from worker.settings import WorkerRole

LEGACY_EXECUTION_TOPICS = {
    "developers_hub.delivery.process_build": IMAGE_BUILD_TOPIC,
    "developers_hub.delivery.process_customer_build": IMAGE_BUILD_WORKFLOW_TOPIC,
    "developers_hub.delivery.cancel_customer_build": IMAGE_BUILD_CANCEL_TOPIC,
    "developers_hub.delivery.process_deployment": APPLICATION_DEPLOY_TOPIC,
    "developers_hub.delivery.process_customer_deployment": APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    "developers_hub.environments.deploy_preview": PREVIEW_DEPLOY_TOPIC,
    "developers_hub.environments.cleanup_pull_request_preview": PREVIEW_CLEANUP_TOPIC,
    "developers_hub.hosting.publish_configuration": HOSTING_CONFIGURATION_PUBLISH_TOPIC,
    "developers_hub.hosting.configure_delivery": HOSTING_DELIVERY_CONFIGURE_TOPIC,
    "developers_hub.hosting.disconnect_delivery": HOSTING_DELIVERY_DISCONNECT_TOPIC,
    "devops_platform.resources.process_operation": RESOURCE_OPERATION_TOPIC,
    "developers_hub.infrastructure.verify_server": SERVER_VERIFY_TOPIC,
    "developers_hub.infrastructure.configure_server": SERVER_CONFIGURE_TOPIC,
    "developers_hub.infrastructure.terraform_plan": TERRAFORM_PLAN_TOPIC,
    "developers_hub.infrastructure.terraform_apply": TERRAFORM_APPLY_TOPIC,
    "ownlayer.source_control.prepare_repository_source": SOURCE_PREPARATION_TOPIC,
    "developers_hub.source_control.create_private_repository": PRIVATE_REPOSITORY_CREATION_TOPIC,
    "developers_hub.source_control.publish_source_import": SOURCE_IMPORT_TOPIC,
}

LEGACY_SCHEDULED_TASKS = {
    "developers_hub.delivery.recover_builds": "image.build.recover.v1",
    "developers_hub.delivery.recover_deployments": "application.deploy.recover.v1",
    "developers_hub.environments.recover_preview_deployments": "preview.deploy.recover.v1",
    "developers_hub.environments.expire_instances": "environment.expire.v1",
    "developers_hub.environments.cleanup_closed_pull_requests": ("preview.sweep.v1"),
    "developers_hub.hosting.recover_mutations": "hosting.mutation.recover.v1",
    "developers_hub.infrastructure.recover_server_verifications": "server.verify.recover.v1",
    "developers_hub.infrastructure.recover_server_configurations": ("server.configure.recover.v1"),
    "developers_hub.infrastructure.recover_terraform_runs": "terraform.recover.v1",
    "devops_platform.resources.recover_operations": "resource.operation.recover.v1",
    "devops_platform.resources.reconcile_provider_state": "resource.provider.reconcile.v1",
    "devops_platform.resources.sweep_expired": "resource.expire.v1",
    "ownlayer.source_control.recover_source_preparations": "source.prepare.recover.v1",
    "developers_hub.source_control.recover_external_operations": "source.operation.recover.v1",
}


def canonical_topic(topic: str) -> str:
    return LEGACY_EXECUTION_TOPICS.get(topic, topic)


def register_legacy_task_aliases(role: WorkerRole | None = None) -> None:
    """Register aliases without schedule metadata so old deliveries still execute."""
    brokers = (
        (infrastructure_broker,)
        if role is WorkerRole.PROVISIONING
        else (application_broker,)
        if role is WorkerRole.APPLICATION
        else (application_broker, infrastructure_broker)
    )
    aliases = {**LEGACY_EXECUTION_TOPICS, **LEGACY_SCHEDULED_TASKS}
    for broker in brokers:
        for legacy_name, canonical_name in aliases.items():
            target = broker.local_task_registry.get(canonical_name)
            if target is None or legacy_name in broker.local_task_registry:
                continue
            execution_labels = {
                name: value for name, value in target.labels.items() if name != "schedule"
            }
            broker.task(task_name=legacy_name, **execution_labels)(target.original_func)
