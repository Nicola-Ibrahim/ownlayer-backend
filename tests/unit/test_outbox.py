from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.messages.environments import (
    PULL_REQUEST_PREVIEW_CLEANUP,
    PullRequestPreviewCleanupRequested,
)
from hub.application.messages.resources import ResourceOperationRequested
from hub.infra.persistence.outbox import SQLAlchemyTransactionalOutbox, enqueue_hub_message
from shared.outbox.model import OutboxMessage, OutboxStatus
from shared.outbox.repository import enqueue_or_rearm_outbox_message, enqueue_outbox_message
from worker.persistence import outbox as worker_outbox
from worker.persistence.outbox import WorkerTransactionalOutbox
from worker.relay import OutboxRelay


class _Transaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_: object) -> None:
        return None


class _Result:
    def __init__(self, value: object | None) -> None:
        self.value = value

    def scalar_one_or_none(self) -> object | None:
        return self.value


class _Session:
    def __init__(self, rows: list[OutboxMessage], *, complete: bool) -> None:
        self.rows = rows
        self.complete = complete
        self.executed = 0

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def begin(self) -> _Transaction:
        return _Transaction()

    async def scalars(self, _statement: object) -> _ScalarResult:
        return _ScalarResult(self.rows)

    async def execute(self, _statement: object) -> _Result:
        self.executed += 1
        return _Result(uuid4() if self.complete else None)


class _ScalarResult:
    def __init__(self, rows: list[OutboxMessage]) -> None:
        self.rows = rows

    def all(self) -> list[OutboxMessage]:
        return self.rows


class _Sessions:
    def __init__(self, rows: list[OutboxMessage], *, complete: bool) -> None:
        self.rows = rows
        self.complete = complete
        self.created: list[_Session] = []

    def __call__(self) -> _Session:
        session = _Session(self.rows if not self.created else [], complete=self.complete)
        self.created.append(session)
        return session


class _Publisher:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.messages: list[tuple[str, Mapping[str, Any], object]] = []

    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: object) -> None:
        if self.error is not None:
            raise self.error
        self.messages.append((topic, payload, message_id))


class _EnqueueSession:
    def __init__(self) -> None:
        self.statements: list[object] = []

    async def execute(self, statement: object) -> None:
        self.statements.append(statement)


class _ReturningResult:
    def __init__(self, value: object | None) -> None:
        self.value = value

    def scalar_one_or_none(self) -> object | None:
        return self.value


class _RearmSession:
    def __init__(self, result_id: object | None) -> None:
        self.result_id = result_id
        self.statement: object | None = None

    async def execute(self, statement: object) -> _ReturningResult:
        self.statement = statement
        return _ReturningResult(self.result_id)


def _message() -> OutboxMessage:
    return OutboxMessage(
        id=uuid4(),
        topic="devops_platform.resources.process_operation",
        payload={"operation_id": str(uuid4())},
        status=OutboxStatus.PENDING,
    )


def test_enqueue_uses_conflict_safe_deterministic_message_id() -> None:
    async def run() -> None:
        session = _EnqueueSession()
        message_id = uuid4()
        result = await enqueue_outbox_message(
            cast(AsyncSession, session),
            "devops_platform.resources.process_operation",
            {"operation_id": str(uuid4())},
            message_id=message_id,
        )

        assert result == message_id
        compiled = str(cast(Any, session.statements[0]).compile(dialect=dialect()))  # type: ignore[no-untyped-call]
        assert "ON CONFLICT (id) DO NOTHING" in compiled

    asyncio.run(run())


def test_pull_request_cleanup_is_deduplicated_in_transactional_outbox() -> None:
    async def run() -> None:
        session = _EnqueueSession()
        delivery_id = uuid4()
        await enqueue_hub_message(
            cast(AsyncSession, session),
            PullRequestPreviewCleanupRequested(
                provider_repository_id="123456",
                pull_request_number=27,
                delivery_id=delivery_id,
            ),
        )

        statement = cast(Any, session.statements[0])
        compiled = statement.compile(dialect=dialect())  # type: ignore[no-untyped-call]
        assert compiled.params["id"] == delivery_id
        assert compiled.params["topic"] == PULL_REQUEST_PREVIEW_CLEANUP
        assert compiled.params["payload"] == {
            "provider_repository_id": "123456",
            "pull_request_number": 27,
        }
        assert "ON CONFLICT (id) DO NOTHING" in str(compiled)

    asyncio.run(run())


def test_resource_dispatch_ids_are_deterministic_per_operation_attempt() -> None:
    operation_id = uuid4()
    first = ResourceOperationRequested(operation_id, attempt=0)
    duplicate = ResourceOperationRequested(operation_id, attempt=0)
    retry = ResourceOperationRequested(operation_id, attempt=1)

    assert first.message_id == duplicate.message_id
    assert retry.message_id != first.message_id
    assert first.payload() == {"operation_id": str(operation_id)}


def test_transactional_outbox_writes_through_the_callers_session() -> None:
    async def run() -> None:
        session = _EnqueueSession()
        message = ResourceOperationRequested(uuid4(), attempt=2)

        await SQLAlchemyTransactionalOutbox(cast(AsyncSession, session)).schedule(message)

        assert len(session.statements) == 1
        parameters = (
            cast(Any, session.statements[0])
            .compile(  # type: ignore[no-untyped-call]
                dialect=dialect()
            )
            .params
        )
        assert parameters["id"] == message.message_id
        assert parameters["topic"] == message.topic
        assert parameters["payload"] == message.payload()

    asyncio.run(run())


def test_worker_outbox_adapts_hub_messages_to_shared_persistence(monkeypatch) -> None:
    calls: list[tuple[object, ...]] = []

    async def enqueue(session, topic, payload, **kwargs):
        calls.append(("enqueue", session, topic, payload, kwargs))
        return kwargs["message_id"]

    async def rearm(session, topic, payload, message_id, **kwargs):
        calls.append(("rearm", session, topic, payload, message_id, kwargs))
        return True

    monkeypatch.setattr(worker_outbox, "enqueue_outbox_message", enqueue)
    monkeypatch.setattr(worker_outbox, "enqueue_or_rearm_outbox_message", rearm)
    session = cast(AsyncSession, object())
    message = ResourceOperationRequested(uuid4())
    available_at = datetime.now(UTC)
    now = datetime.now(UTC)
    cooldown = timedelta(minutes=1)
    adapter = WorkerTransactionalOutbox(session)

    async def run() -> None:
        await adapter.schedule(message, available_at=available_at)
        assert await adapter.rearm(message, now=now, cooldown=cooldown)

    asyncio.run(run())

    assert calls[0][:4] == ("enqueue", session, message.topic, message.payload())
    assert calls[0][4] == {"message_id": message.message_id, "available_at": available_at}
    assert calls[1][:5] == ("rearm", session, message.topic, message.payload(), message.message_id)
    assert calls[1][5] == {"now": now, "cooldown": cooldown}


@pytest.mark.parametrize(
    ("database_result", "expected"),
    [
        pytest.param("inserted", True, id="first-insert"),
        pytest.param(None, False, id="fresh-published-duplicate"),
        pytest.param("rearmed", True, id="stale-published-rearm"),
        pytest.param(None, False, id="pending-row-no-op"),
        pytest.param(None, False, id="publishing-row-no-op"),
    ],
)
def test_enqueue_or_rearm_uses_published_age_guard(
    database_result: str | None, expected: bool
) -> None:
    async def run() -> None:
        now = datetime(2026, 12, 4, tzinfo=UTC)
        message_id = uuid4()
        session = _RearmSession(message_id if database_result is not None else None)

        result = await enqueue_or_rearm_outbox_message(
            cast(AsyncSession, session),
            "devops_platform.resources.process_operation",
            {"operation_id": str(uuid4())},
            message_id,
            now=now,
            cooldown=timedelta(minutes=5),
        )

        assert result is expected
        assert session.statement is not None
        compiled = str(cast(Any, session.statement).compile(dialect=dialect()))  # type: ignore[no-untyped-call]
        assert "ON CONFLICT (id) DO UPDATE" in compiled
        assert "outbox_messages.status =" in compiled
        assert "outbox_messages.published_at <=" in compiled
        assert "claim_token" in compiled

    asyncio.run(run())


def test_relay_publishes_claimed_message_and_marks_it_complete() -> None:
    async def run() -> None:
        message = _message()
        sessions = _Sessions([message], complete=True)
        publisher = _Publisher()
        relay = OutboxRelay(
            cast(async_sessionmaker[AsyncSession], sessions),
            publisher,
            batch_size=10,
            lease=timedelta(seconds=30),
            retry_delay=timedelta(seconds=5),
        )

        result = await relay.publish_due()

        assert result.claimed == result.published == 1
        assert result.failed == 0
        assert publisher.messages == [(message.topic, message.payload, message.id)]
        assert sessions.created[1].executed == 1

    asyncio.run(run())


def test_relay_records_safe_retry_when_broker_publish_fails() -> None:
    async def run() -> None:
        message = _message()
        sessions = _Sessions([message], complete=False)
        publisher = _Publisher(error=RuntimeError("credentials must not be persisted"))
        relay = OutboxRelay(
            cast(async_sessionmaker[AsyncSession], sessions),
            publisher,
            batch_size=10,
            lease=timedelta(seconds=30),
            retry_delay=timedelta(seconds=5),
        )

        result = await relay.publish_due()

        assert result.claimed == 1
        assert result.published == 0
        assert result.failed == 1
        assert sessions.created[1].executed == 1

    asyncio.run(run())


def test_relay_times_out_publication_before_its_claim_lease_expires() -> None:
    async def run() -> None:
        message = _message()
        sessions = _Sessions([message], complete=False)

        class SlowPublisher:
            async def publish(self, topic, payload, message_id) -> None:
                await asyncio.sleep(0.1)

        relay = OutboxRelay(
            cast(async_sessionmaker[AsyncSession], sessions),
            SlowPublisher(),
            batch_size=10,
            lease=timedelta(seconds=0.02),
            retry_delay=timedelta(seconds=5),
        )

        result = await relay.publish_due()

        assert result.claimed == 1
        assert result.published == 0
        assert result.failed == 1
        assert sessions.created[1].executed == 1

    asyncio.run(run())


def test_relay_reclaims_expired_claim_left_by_a_crashed_relay() -> None:
    async def run() -> None:
        message = _message()
        message.status = OutboxStatus.PUBLISHING
        message.claim_token = uuid4()
        message.claim_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        message.attempt_count = 1
        sessions = _Sessions([message], complete=True)
        publisher = _Publisher()
        relay = OutboxRelay(
            cast(async_sessionmaker[AsyncSession], sessions),
            publisher,
            batch_size=10,
            lease=timedelta(seconds=30),
            retry_delay=timedelta(seconds=5),
        )

        result = await relay.publish_due()

        assert result.claimed == result.published == 1
        assert message.status is OutboxStatus.PUBLISHING
        assert message.attempt_count == 2
        assert message.claim_expires_at is not None
        assert message.claim_expires_at > datetime.now(UTC)
        assert publisher.messages == [(message.topic, message.payload, message.id)]
        assert sessions.created[1].executed == 1

    asyncio.run(run())


def test_relay_republishes_with_the_same_task_id_after_uncertain_delivery() -> None:
    async def run() -> None:
        message = _message()
        publisher = _Publisher()
        first_relay = OutboxRelay(
            cast(async_sessionmaker[AsyncSession], _Sessions([message], complete=False)),
            publisher,
            batch_size=1,
            lease=timedelta(seconds=30),
            retry_delay=timedelta(seconds=5),
        )

        first_result = await first_relay.publish_due()
        assert first_result.claimed == 1
        assert first_result.published == 0
        assert message.status is OutboxStatus.PUBLISHING

        message.claim_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        second_relay = OutboxRelay(
            cast(async_sessionmaker[AsyncSession], _Sessions([message], complete=True)),
            publisher,
            batch_size=1,
            lease=timedelta(seconds=30),
            retry_delay=timedelta(seconds=5),
        )

        second_result = await second_relay.publish_due()

        assert second_result.published == 1
        assert len(publisher.messages) == 2
        assert publisher.messages[0][2] == publisher.messages[1][2] == message.id

    asyncio.run(run())
