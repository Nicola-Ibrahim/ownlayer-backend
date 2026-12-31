"""Public execution-message names, payloads, and durable identifiers."""

import json
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest

from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_TOPIC,
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    IMAGE_BUILD_CANCEL_TOPIC,
    IMAGE_BUILD_TOPIC,
    IMAGE_BUILD_WORKFLOW_TOPIC,
    PREVIEW_CLEANUP_TOPIC,
    PREVIEW_DEPLOY_TOPIC,
    application_deploy,
    cancel_workflow_image_build,
    cleanup_pull_request_preview,
    image_build,
    preview_deploy,
    workflow_application_deploy,
    workflow_image_build,
)
from ownlayer_contracts.hosting import (
    HOSTING_CONFIGURATION_PUBLISH_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_TOPIC,
    HOSTING_DELIVERY_DISCONNECT_TOPIC,
    configure_hosting_delivery,
    disconnect_hosting_delivery,
    publish_hosting_configuration,
)
from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_V2_TOPIC,
    TERRAFORM_APPLY_TOPIC,
    TERRAFORM_PLAN_TOPIC,
    apply_customer_terraform,
    configure_customer_server,
    plan_customer_terraform,
    verify_customer_server_v2,
)
from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_TOPIC,
    resource_operation,
)
from ownlayer_contracts.source_control import (
    PRIVATE_REPOSITORY_CREATION_TOPIC,
    SOURCE_IMPORT_TOPIC,
    SOURCE_PREPARATION_TOPIC,
    create_private_repository,
    import_source,
    prepare_source,
)

_EXECUTION_DEADLINE = datetime(2026, 12, 30, tzinfo=UTC)


def test_execution_messages_have_canonical_topics_and_json_payloads() -> None:
    project_id, environment_id, build_id, deployment_id = (UUID(int=i) for i in range(1, 5))
    operation_id, run_id, preparation_id, creation_id, import_id = (
        UUID(int=i) for i in range(5, 10)
    )
    delivery_id = UUID(int=10)
    deadline_at = datetime(2026, 12, 30, tzinfo=UTC)
    messages = (
        (image_build(build_id, 2), IMAGE_BUILD_TOPIC, {"build_id": str(build_id), "generation": 2}),
        (
            workflow_image_build(build_id, 2, version=8),
            IMAGE_BUILD_WORKFLOW_TOPIC,
            {"build_id": str(build_id), "generation": 2, "version": 8},
        ),
        (
            cancel_workflow_image_build(build_id, 2),
            IMAGE_BUILD_CANCEL_TOPIC,
            {"build_id": str(build_id), "generation": 2},
        ),
        (
            application_deploy(deployment_id, 3),
            APPLICATION_DEPLOY_TOPIC,
            {"deployment_id": str(deployment_id), "generation": 3},
        ),
        (
            workflow_application_deploy(deployment_id, 3, version=9),
            APPLICATION_DEPLOY_WORKFLOW_TOPIC,
            {"deployment_id": str(deployment_id), "generation": 3, "version": 9},
        ),
        (
            preview_deploy(project_id, environment_id, build_id),
            PREVIEW_DEPLOY_TOPIC,
            {
                "project_id": str(project_id),
                "environment_id": str(environment_id),
                "build_id": str(build_id),
            },
        ),
        (
            cleanup_pull_request_preview("repo-1", 17, delivery_id),
            PREVIEW_CLEANUP_TOPIC,
            {"provider_repository_id": "repo-1", "pull_request_number": 17},
        ),
        (
            publish_hosting_configuration(project_id, 4),
            HOSTING_CONFIGURATION_PUBLISH_TOPIC,
            {"project_id": str(project_id), "revision": 4},
        ),
        (
            configure_hosting_delivery(project_id, 4),
            HOSTING_DELIVERY_CONFIGURE_TOPIC,
            {"project_id": str(project_id), "revision": 4},
        ),
        (
            disconnect_hosting_delivery(project_id, 4),
            HOSTING_DELIVERY_DISCONNECT_TOPIC,
            {"project_id": str(project_id), "revision": 4},
        ),
        (
            resource_operation(operation_id, 5),
            RESOURCE_OPERATION_TOPIC,
            {"operation_id": str(operation_id)},
        ),
        (
            verify_customer_server_v2(operation_id, 6, 8, datetime(2026, 12, 20, tzinfo=UTC)),
            SERVER_VERIFY_V2_TOPIC,
            {
                "operation_id": str(operation_id),
                "generation": 6,
                "expected_server_version": 8,
                "deadline_at": "2026-12-20T00:00:00Z",
            },
        ),
        (
            configure_customer_server(operation_id, 7, 0, deadline_at),
            SERVER_CONFIGURE_TOPIC,
            {
                "operation_id": str(operation_id),
                "generation": 7,
                "expected_server_version": 0,
                "deadline_at": "2026-12-30T00:00:00Z",
            },
        ),
        (
            plan_customer_terraform(run_id, 8, 3, 5, deadline_at),
            TERRAFORM_PLAN_TOPIC,
            {
                "run_id": str(run_id),
                "generation": 8,
                "stage": "plan",
                "stack_revision": 3,
                "expected_stack_version": 5,
                "deadline_at": "2026-12-30T00:00:00Z",
            },
        ),
        (
            apply_customer_terraform(run_id, 9, 4, 6, deadline_at),
            TERRAFORM_APPLY_TOPIC,
            {
                "run_id": str(run_id),
                "generation": 9,
                "stage": "apply",
                "stack_revision": 4,
                "expected_stack_version": 6,
                "deadline_at": "2026-12-30T00:00:00Z",
            },
        ),
        (
            prepare_source(preparation_id, 10, UUID(int=2)),
            SOURCE_PREPARATION_TOPIC,
            {
                "preparation_id": str(preparation_id),
                "generation": 10,
                "project_id": str(UUID(int=2)),
            },
        ),
        (
            create_private_repository(creation_id),
            PRIVATE_REPOSITORY_CREATION_TOPIC,
            {"creation_id": str(creation_id)},
        ),
        (import_source(import_id), SOURCE_IMPORT_TOPIC, {"import_id": str(import_id)}),
    )

    for message, topic, payload in messages:
        assert message.topic == topic
        assert message.payload == payload
        assert json.loads(json.dumps(message.payload)) == payload


@pytest.mark.parametrize(
    ("message", "identity"),
    [
        (
            image_build(UUID(int=1), 2),
            "developers-hub:build:00000000-0000-0000-0000-000000000001:2",
        ),
        (
            workflow_image_build(UUID(int=1), 2, version=8),
            "developers-hub:customer-build-observation:00000000-0000-0000-0000-000000000001:2:8",
        ),
        (
            cancel_workflow_image_build(UUID(int=1), 2),
            "developers-hub:customer-build-cancel:00000000-0000-0000-0000-000000000001:2",
        ),
        (
            application_deploy(UUID(int=1), 2),
            "developers-hub:deployment:00000000-0000-0000-0000-000000000001:2",
        ),
        (
            workflow_application_deploy(UUID(int=1), 2, version=8),
            "developers-hub:customer-deployment-observation:00000000-0000-0000-0000-000000000001:2:8",
        ),
        (
            resource_operation(UUID(int=1), 4),
            "developers-hub:resource-operation:00000000-0000-0000-0000-000000000001:4",
        ),
        (
            verify_customer_server_v2(UUID(int=1), 4, 8, datetime(2026, 12, 20, tzinfo=UTC)),
            "developers-hub:vps-verification:v2:00000000-0000-0000-0000-000000000001:4",
        ),
        (
            configure_customer_server(UUID(int=1), 4, 0, _EXECUTION_DEADLINE),
            "developers-hub:vps-configuration:00000000-0000-0000-0000-000000000001:4",
        ),
        (
            plan_customer_terraform(UUID(int=1), 4, 1, 3, _EXECUTION_DEADLINE),
            "developers-hub:terraform:00000000-0000-0000-0000-000000000001:plan:4:3",
        ),
        (
            apply_customer_terraform(UUID(int=1), 4, 1, 3, _EXECUTION_DEADLINE),
            "developers-hub:terraform:00000000-0000-0000-0000-000000000001:apply:4:3",
        ),
        (
            preview_deploy(UUID(int=1), UUID(int=2), UUID(int=3)),
            "developers-hub:preview-deployment:00000000-0000-0000-0000-000000000002:00000000-0000-0000-0000-000000000003",
        ),
        (
            publish_hosting_configuration(UUID(int=1), 4),
            "developers-hub:hosting-publication:00000000-0000-0000-0000-000000000001:4",
        ),
        (
            configure_hosting_delivery(UUID(int=1), 4),
            "developers-hub:hosting-delivery-configure:00000000-0000-0000-0000-000000000001:4",
        ),
        (
            disconnect_hosting_delivery(UUID(int=1), 4),
            "developers-hub:hosting-delivery-disconnect:00000000-0000-0000-0000-000000000001:4",
        ),
        (
            prepare_source(UUID(int=1), 4, UUID(int=2)),
            "ownlayer:source-preparation:00000000-0000-0000-0000-000000000001:4",
        ),
        (
            create_private_repository(UUID(int=1)),
            "developers-hub:private-repository:00000000-0000-0000-0000-000000000001",
        ),
        (
            import_source(UUID(int=1)),
            "developers-hub:source-import:00000000-0000-0000-0000-000000000001",
        ),
    ],
)
def test_historical_uuid5_identity_inputs_are_preserved(message, identity: str) -> None:
    assert message.message_id == uuid5(NAMESPACE_URL, identity)


def test_initial_customer_workflow_uses_initial_identity_and_webhook_uses_delivery_id() -> None:
    aggregate_id = UUID(int=1)
    initial = workflow_image_build(aggregate_id, 2)
    ordinary = image_build(aggregate_id, 2)
    deployment_initial = workflow_application_deploy(aggregate_id, 2)
    deployment_ordinary = application_deploy(aggregate_id, 2)
    delivery_id = UUID(int=3)
    cleanup = cleanup_pull_request_preview("repo-1", 1, delivery_id)

    assert initial.message_id == ordinary.message_id
    assert deployment_initial.message_id == deployment_ordinary.message_id
    assert "version" not in initial.payload
    assert "version" not in deployment_initial.payload
    assert cleanup.message_id == delivery_id


@pytest.mark.parametrize("attempt", [-1, True, 1.5])
def test_resource_operation_rejects_invalid_attempts(attempt: object) -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        resource_operation(UUID(int=1), attempt)  # type: ignore[arg-type]
