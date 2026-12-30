"""PostgreSQL persistence checks for durable outbox relay delivery."""

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_foundation_postgres import async_engine_for

from ownlayer_contracts.delivery import (
    IMAGE_BUILD_TOPIC,
)
from shared.outbox.model import OutboxMessage, OutboxStatus
from shared.outbox.relay import OutboxRelay

pytestmark = pytest.mark.postgres


class _Publisher:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.messages: list[tuple[str, Mapping[str, Any], UUID]] = []

    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: UUID) -> None:
        if self.error is not None:
            raise self.error
        self.messages.append((topic, payload, message_id))


def test_relay_retries_broker_failure_and_recovers_expired_claim(postgres_engine) -> None:
    database = async_engine_for(postgres_engine)
    sessions = async_sessionmaker(database, expire_on_commit=False)
    message_id = uuid4()
    now = datetime.now(UTC)

    async def execute() -> None:
        async with sessions() as session, session.begin():
            session.add(
                OutboxMessage(
                    id=message_id,
                    topic=IMAGE_BUILD_TOPIC,
                    payload={"build_id": str(uuid4()), "generation": 3},
                    status=OutboxStatus.PENDING,
                    available_at=now - timedelta(seconds=1),
                )
            )

        failure_publisher = _Publisher(error=RuntimeError("private broker detail"))
        failed = await OutboxRelay(
            sessions,
            failure_publisher,
            batch_size=10,
            lease=timedelta(seconds=30),
            retry_delay=timedelta(seconds=1),
        ).publish_due()
        assert failed.claimed == 1
        assert failed.failed == 1

        async with sessions() as session:
            row = await session.get(OutboxMessage, message_id)
            assert row is not None
            assert row.status == OutboxStatus.PENDING
            assert row.last_error_code == "broker_publish_failed"
            assert row.available_at > datetime.now(UTC)
            assert row.claim_token is None
            row.available_at = datetime.now(UTC) - timedelta(seconds=1)
            row.status = OutboxStatus.PUBLISHING
            row.claim_token = uuid4()
            row.claim_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            row.attempt_count = 2
            await session.commit()

        publisher = _Publisher()
        result = await OutboxRelay(
            sessions,
            publisher,
            batch_size=10,
            lease=timedelta(seconds=30),
            retry_delay=timedelta(seconds=1),
        ).publish_due()
        assert result.claimed == result.published == 1
        assert result.failed == 0
        assert len(publisher.messages) == 1
        assert publisher.messages[0][2] == message_id

        async with sessions() as session:
            row = await session.get(OutboxMessage, message_id)
            assert row is not None
            assert row.status == OutboxStatus.PUBLISHED
            assert row.attempt_count == 3
            assert row.claim_token is None
            assert row.claim_expires_at is None
            assert row.published_at is not None

        duplicate = await OutboxRelay(
            sessions,
            publisher,
            batch_size=10,
            lease=timedelta(seconds=30),
            retry_delay=timedelta(seconds=1),
        ).publish_due()
        assert duplicate.claimed == duplicate.published == 0
        assert len(publisher.messages) == 1

    try:
        asyncio.run(execute())
    finally:
        asyncio.run(database.dispose())


def test_relay_does_not_publish_unavailable_messages(postgres_engine) -> None:
    database = async_engine_for(postgres_engine)
    sessions = async_sessionmaker(database, expire_on_commit=False)
    message_id = uuid4()

    async def execute() -> None:
        async with sessions() as session, session.begin():
            session.add(
                OutboxMessage(
                    id=message_id,
                    topic=IMAGE_BUILD_TOPIC,
                    payload={"build_id": str(uuid4()), "generation": 1},
                    status=OutboxStatus.PENDING,
                    available_at=datetime.now(UTC) + timedelta(minutes=5),
                )
            )
        publisher = _Publisher()
        result = await OutboxRelay(
            sessions,
            publisher,
            batch_size=10,
            lease=timedelta(seconds=30),
            retry_delay=timedelta(seconds=1),
        ).publish_due()
        assert result.claimed == result.published == 0
        assert publisher.messages == []

        async with sessions() as session:
            row = await session.scalar(select(OutboxMessage).where(OutboxMessage.id == message_id))
            assert row is not None
            assert row.status == OutboxStatus.PENDING
            assert row.attempt_count == 0

    try:
        asyncio.run(execute())
    finally:
        asyncio.run(database.dispose())
