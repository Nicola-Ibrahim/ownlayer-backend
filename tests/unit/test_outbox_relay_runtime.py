import asyncio
from types import SimpleNamespace

from shared.outbox.relay import run_relay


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
