"""Worker jobs are registered as Taskiq tasks, not polling entrypoints."""

from hub.application.messages.resources import RESOURCE_OPERATION, RESOURCE_PROVIDER_RECONCILIATION
from worker.brokers import application_broker as broker
from worker.subscribers.resources import (
    process_resource_operation,
    reconcile_provider_state,
)


def test_resource_operation_task_is_registered_with_the_shared_broker():
    assert broker.find_task(RESOURCE_OPERATION) is process_resource_operation
    assert broker.find_task(RESOURCE_PROVIDER_RECONCILIATION) is reconcile_provider_state
