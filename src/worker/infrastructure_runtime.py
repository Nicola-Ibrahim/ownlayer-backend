"""TaskIQ worker entry point for isolated customer infrastructure execution."""

from worker.brokers import infrastructure_broker as broker
from worker.infrastructure_composition import (
    make_infrastructure_worker_container,
    validate_infrastructure_worker,
)
from worker.runtime_hooks import bind_worker_runtime
from worker.subscribers import infrastructure

_ = infrastructure
container = make_infrastructure_worker_container()
bind_worker_runtime(broker, container, on_startup=validate_infrastructure_worker)
