import pytest

from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    InfrastructureTargetUnavailable,
    TargetCapability,
)


def target(*, available: bool, capabilities: frozenset[TargetCapability]) -> InfrastructureTarget:
    return InfrastructureTarget(
        id="local",
        name="Local Docker",
        provider=InfrastructureProvider.DOCKER,
        capabilities=capabilities,
        available=available,
        configuration_reference="WORKER_DOCKER_URL",
        capacity=Capacity(10, 10000, 10737418240, 107374182400),
    )


def test_target_accepts_a_configured_supported_capability() -> None:
    configured = target(
        available=True,
        capabilities=frozenset({TargetCapability.POSTGRES_DATABASE}),
    )

    configured.require(TargetCapability.POSTGRES_DATABASE)


@pytest.mark.parametrize(
    "configured",
    (
        target(available=False, capabilities=frozenset({TargetCapability.POSTGRES_DATABASE})),
        target(available=True, capabilities=frozenset()),
    ),
)
def test_target_rejects_unavailable_or_unsupported_capability(
    configured: InfrastructureTarget,
) -> None:
    with pytest.raises(InfrastructureTargetUnavailable):
        configured.require(TargetCapability.POSTGRES_DATABASE)
