"""TaskIQ worker entry point for application execution subscribers."""

from worker.brokers import application_broker as broker
from worker.composition import make_worker_container
from worker.runtime_hooks import bind_worker_runtime
from worker.subscribers import builds, deployments, environments, resources, source_control

_ = builds, deployments, environments, resources, source_control
container = make_worker_container()
bind_worker_runtime(broker, container)
