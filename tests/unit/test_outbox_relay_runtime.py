import asyncio
import os
from types import SimpleNamespace

from shared.outbox import OutboxRelay
from worker.relay import make_outbox_relay, run_relay


def test_relay_composition_does_not_require_provider_credentials(monkeypatch) -> None:
    credential_settings = (
        "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY",
        "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID",
        "BACKEND_GITHUB_APP_ID",
        "BACKEND_GITHUB_APP_PRIVATE_KEY",
        "BACKEND_AWS_ACCESS_KEY_ID",
        "BACKEND_AWS_SECRET_ACCESS_KEY",
        "BACKEND_DOCKER_TLS_PRIVATE_KEY_PEM",
        "BACKEND_BUILD_REGISTRY_PASSWORD",
        "BACKEND_DEPLOYMENT_REGISTRY_PASSWORD",
    )
    for setting in credential_settings:
        monkeypatch.delenv(setting, raising=False)
    assert "DATABASE_URL" in os.environ

    async def run() -> None:
        container, relay, _settings = await make_outbox_relay()
        try:
            assert isinstance(relay, OutboxRelay)
        finally:
            await container.close()

    asyncio.run(run())


def test_relay_runtime_stops_gracefully_when_signalled() -> None:
    async def run() -> None:
        stopping = asyncio.Event()

        class Relay:
            calls = 0

            async def publish_due(self):
                self.calls += 1
                stopping.set()
                return SimpleNamespace(claimed=0)

        relay = Relay()
        await run_relay(relay, poll_interval=0.01, stopping=stopping)
        assert relay.calls == 1

    asyncio.run(run())


def test_relay_runtime_retries_after_transient_database_error() -> None:
    async def run() -> None:
        stopping = asyncio.Event()

        class Relay:
            calls = 0

            async def publish_due(self):
                self.calls += 1
                if self.calls == 1:
                    raise OSError("temporary database failure")
                stopping.set()
                return SimpleNamespace(claimed=1)

        relay = Relay()
        await run_relay(relay, poll_interval=0.01, stopping=stopping)
        assert relay.calls == 2

    asyncio.run(run())


def test_relay_starts_and_shuts_down_both_taskiq_brokers(monkeypatch) -> None:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from worker import relay as relay_runtime

    events: list[str] = []

    class Container:
        async def get(self, dependency):
            assert dependency is AsyncEngine
            events.append("engine")
            return object()

        async def close(self):
            events.append("container.close")

    class Broker:
        def __init__(self, name):
            self.name = name

        async def startup(self):
            events.append(f"{self.name}.startup")

        async def shutdown(self):
            events.append(f"{self.name}.shutdown")

    container = Container()
    settings = SimpleNamespace(outbox_poll_interval_seconds=0.1)

    async def compose():
        return container, object(), settings

    async def relay_loop(relay, *, poll_interval, stopping):
        assert poll_interval == settings.outbox_poll_interval_seconds
        events.append("relay.run")
        stopping.set()

    monkeypatch.setattr(relay_runtime, "make_outbox_relay", compose)
    monkeypatch.setattr(relay_runtime, "run_relay", relay_loop)
    monkeypatch.setattr(relay_runtime, "application_broker", Broker("application"))
    monkeypatch.setattr(relay_runtime, "infrastructure_broker", Broker("infrastructure"))

    asyncio.run(relay_runtime.serve())

    assert events == [
        "engine",
        "application.startup",
        "infrastructure.startup",
        "relay.run",
        "infrastructure.shutdown",
        "application.shutdown",
        "container.close",
    ]
