"""PostgreSQL durability and tenant constraints for customer VPS verification."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from test_foundation_postgres import async_engine_for

from backend_core.db.unit_of_work import SQLAlchemyUnitOfWork
from conftest import add_test_organization
from hub.domain.infrastructure.server import CustomerVps
from hub.domain.infrastructure.server_configuration import ServerConfigurationOperation
from hub.domain.infrastructure.server_verification import ServerVerificationOperation
from hub.infra.persistence.infrastructure.models import (
    CustomerVpsRow,
    ServerVerificationOperationRow,
)
from hub.infra.persistence.infrastructure.servers import (
    SQLAlchemyCustomerVpsRepository,
    SQLAlchemyServerConfigurationRepository,
    SQLAlchemyServerVerificationRepository,
)
from identity.infra.persistence.models.user import UserRow
from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_V2_TOPIC,
    configure_customer_server,
    verify_customer_server_v2,
)
from shared.outbox.model import OutboxMessage
from shared.outbox.writer import SQLAlchemyOutboxWriter

pytestmark = pytest.mark.postgres


def test_vps_verification_operation_and_outbox_share_one_transaction(postgres_engine):
    owner_id, organization_id, server_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    with Session(postgres_engine) as session, session.begin():
        session.add(UserRow(id=owner_id, username=f"vps-owner-{owner_id}"))
        add_test_organization(session, owner_id, organization_id)

    server = CustomerVps.register(
        server_id=server_id,
        organization_id=organization_id,
        name="Customer VPS",
        hostname="customer.example.com",
        port=22,
        username="devops",
        host_key_fingerprint="SHA256:" + "A" * 43,
        now=now,
    )
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=now,
    )
    database = async_engine_for(postgres_engine)

    async def persist() -> None:
        async with AsyncSession(database) as session:
            unit = SQLAlchemyUnitOfWork(session)

            async def commit_request() -> None:
                servers = SQLAlchemyCustomerVpsRepository(session)
                operations = SQLAlchemyServerVerificationRepository(session)
                assert await servers.add(
                    server,
                    credential_ciphertext=b"encrypted-private-key",
                    credential_key_id="key-1",
                )
                assert await operations.add(operation)
                await SQLAlchemyOutboxWriter(session).schedule(
                    verify_customer_server_v2(
                        operation.id,
                        operation.dispatch_generation,
                        operation.expected_server_version,
                        operation.deadline_at,
                    ),
                )

            await unit.run(commit_request)

        async with AsyncSession(database) as session:
            restored = await SQLAlchemyServerVerificationRepository(session).get_latest(
                organization_id=organization_id,
                server_id=server_id,
            )
            assert restored == operation
            assert (
                await SQLAlchemyServerVerificationRepository(session).get_by_id(
                    organization_id=organization_id,
                    server_id=server_id,
                    operation_id=operation.id,
                )
            ) == operation
            assert (
                await SQLAlchemyServerVerificationRepository(session).get_by_id(
                    organization_id=organization_id,
                    server_id=uuid4(),
                    operation_id=operation.id,
                )
                is None
            )
            messages = await session.scalars(
                select(OutboxMessage).where(OutboxMessage.topic == SERVER_VERIFY_V2_TOPIC)
            )
            assert any(
                message.payload
                == verify_customer_server_v2(
                    operation.id,
                    operation.dispatch_generation,
                    operation.expected_server_version,
                    operation.deadline_at,
                ).payload
                for message in messages
            )
            foreign_server = await SQLAlchemyServerVerificationRepository(session).get_active(
                organization_id=uuid4(), server_id=server_id
            )
            assert foreign_server is None
            assert (
                await session.scalar(
                    select(CustomerVpsRow.id).where(CustomerVpsRow.organization_id == uuid4())
                )
                is None
            )

    try:
        asyncio.run(persist())
    finally:
        asyncio.run(database.dispose())


def test_vps_verification_operation_and_outbox_roll_back_together(postgres_engine):
    owner_id, organization_id, server_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    with Session(postgres_engine) as session, session.begin():
        session.add(UserRow(id=owner_id, username=f"vps-rollback-owner-{owner_id}"))
        add_test_organization(session, owner_id, organization_id)

    server = CustomerVps.register(
        server_id=server_id,
        organization_id=organization_id,
        name="Customer VPS",
        hostname="customer.example.com",
        port=22,
        username="devops",
        host_key_fingerprint="SHA256:" + "A" * 43,
        now=now,
    )
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=now,
    )
    database = async_engine_for(postgres_engine)

    async def persist_then_fail() -> None:
        async with AsyncSession(database) as session:
            unit = SQLAlchemyUnitOfWork(session)

            async def write_then_fail() -> None:
                assert await SQLAlchemyCustomerVpsRepository(session).add(
                    server,
                    credential_ciphertext=b"encrypted-private-key",
                    credential_key_id="key-1",
                )
                assert await SQLAlchemyServerVerificationRepository(session).add(operation)
                await SQLAlchemyOutboxWriter(session).schedule(
                    verify_customer_server_v2(
                        operation.id,
                        operation.dispatch_generation,
                        operation.expected_server_version,
                        operation.deadline_at,
                    ),
                )
                raise RuntimeError("fail after all transaction writes")

            with pytest.raises(RuntimeError, match="fail after all transaction writes"):
                await unit.run(write_then_fail)

        async with AsyncSession(database) as session:
            assert await session.get(CustomerVpsRow, server_id) is None
            assert await session.get(ServerVerificationOperationRow, operation.id) is None
            message = await session.scalar(
                select(OutboxMessage).where(
                    OutboxMessage.topic == SERVER_VERIFY_V2_TOPIC,
                    OutboxMessage.payload
                    == verify_customer_server_v2(
                        operation.id,
                        operation.dispatch_generation,
                        operation.expected_server_version,
                        operation.deadline_at,
                    ).payload,
                )
            )
            assert message is None

    try:
        asyncio.run(persist_then_fail())
    finally:
        asyncio.run(database.dispose())


def test_vps_configuration_operation_and_outbox_share_one_transaction(postgres_engine):
    owner_id, organization_id, server_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    with Session(postgres_engine) as session, session.begin():
        session.add(UserRow(id=owner_id, username=f"vps-config-owner-{owner_id}"))
        add_test_organization(session, owner_id, organization_id)

    server = CustomerVps.register(
        server_id=server_id,
        organization_id=organization_id,
        name="Customer VPS",
        hostname="customer.example.com",
        port=22,
        username="devops",
        host_key_fingerprint="SHA256:" + "A" * 43,
        now=now,
    )
    operation = ServerConfigurationOperation.request(
        operation_id=uuid4(),
        organization_id=organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=now,
    )
    database = async_engine_for(postgres_engine)

    async def persist() -> None:
        async with AsyncSession(database) as session, session.begin():
            servers = SQLAlchemyCustomerVpsRepository(session)
            operations = SQLAlchemyServerConfigurationRepository(session)
            assert await servers.add(
                server,
                credential_ciphertext=b"encrypted-private-key",
                credential_key_id="key-1",
            )
            assert await operations.add(operation)
            assert not await operations.add(
                ServerConfigurationOperation.request(
                    operation_id=uuid4(),
                    organization_id=organization_id,
                    server_id=server.id,
                    expected_server_version=server.version,
                    now=now,
                )
            )
            message = configure_customer_server(
                operation.id,
                operation.dispatch_generation,
                operation.expected_server_version,
                operation.deadline_at,
            )
            await SQLAlchemyOutboxWriter(session).schedule(
                message,
                available_at=operation.next_attempt_at,
            )

        async with AsyncSession(database) as session:
            restored = await SQLAlchemyServerConfigurationRepository(session).get_latest(
                organization_id=organization_id,
                server_id=server_id,
            )
            assert restored == operation
            assert (
                await SQLAlchemyServerConfigurationRepository(session).get_by_id(
                    organization_id=organization_id,
                    server_id=server_id,
                    operation_id=operation.id,
                )
            ) == operation
            assert (
                await SQLAlchemyServerConfigurationRepository(session).get_by_id(
                    organization_id=organization_id,
                    server_id=uuid4(),
                    operation_id=operation.id,
                )
                is None
            )
            messages = await session.scalars(
                select(OutboxMessage).where(OutboxMessage.topic == SERVER_CONFIGURE_TOPIC)
            )
            assert any(
                message.payload
                == configure_customer_server(
                    operation.id,
                    operation.dispatch_generation,
                    operation.expected_server_version,
                    operation.deadline_at,
                ).payload
                for message in messages
            )
            assert (
                await SQLAlchemyServerConfigurationRepository(session).get_latest(
                    organization_id=uuid4(), server_id=server_id
                )
                is None
            )

    try:
        asyncio.run(persist())
    finally:
        asyncio.run(database.dispose())
