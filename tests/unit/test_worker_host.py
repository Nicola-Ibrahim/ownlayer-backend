"""Worker jobs are registered as Taskiq tasks, not polling entrypoints."""

from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_TOPIC,
)
from worker.brokers import infrastructure_broker as broker
from worker.tasks.resources import process_resource_operation


def test_resource_operation_task_is_registered_with_the_shared_broker():
    assert broker.find_task(RESOURCE_OPERATION_TOPIC) is process_resource_operation
