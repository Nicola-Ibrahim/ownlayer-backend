"""Lifecycle application actions keep authorization and secrets out of ordinary views."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hub.application.interfaces.provisioning import (
    DatabaseCredentials,
)
from hub.application.interfaces.resources import (
    ResourceConnectionSecret,
)
from hub.application.resources.get_database_connection import (
    GetDatabaseConnectionHandler,
    GetDatabaseConnectionQuery,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.resources.lease import ResourceLease
from hub.domain.resources.resource import (
    DesiredState,
    Resource,
    ResourceEndpoint,
    ResourceName,
    ResourceStatus,
)
from hub.domain.resources.specification import DatabaseSpecification, VirtualMachineSpecification


def test_connection_handler_requires_cipher_before_sensitive_read():
    class ConnectedRepository:
        async def connection(self, **_kwargs):
            raise AssertionError("Unauthorized connection read reached persistence")

    _project_id, resource_id = uuid4(), uuid4()

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            GetDatabaseConnectionHandler(
                ConnectedRepository(), ConnectedRepository(), None
            ).execute(GetDatabaseConnectionQuery(project_id=_project_id, resource_id=resource_id))
        )
    assert error.value.code == "credentials_unavailable"


def test_database_connection_rejects_virtual_machine_before_reading_credentials():
    now = datetime.now(UTC)
    lifecycle = Resource(
        id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("feature-vm"),
        specification=VirtualMachineSpecification(
            "virtual-machine",
            "al2023",
            "aws-ec2",
            "t3.small",
            2000,
            2 * 1024**3,
            32 * 1024**3,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        ),
        lease=ResourceLease(now - timedelta(minutes=5), now + timedelta(hours=1), 7200),
        desired_state=DesiredState.RUNNING,
        status=ResourceStatus.READY,
        revision=1,
        generation=1,
        endpoint=ResourceEndpoint("10.0.0.12", 22),
    )

    class ConnectedRepository:
        async def get_for_update(self, **_kwargs):
            return lifecycle

        async def connection(self, **_kwargs):
            raise AssertionError("VM connection attempted to read database credentials")

    class Cipher:
        def decrypt(self, *_args):
            raise AssertionError("VM connection attempted to decrypt database credentials")

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            GetDatabaseConnectionHandler(
                ConnectedRepository(), ConnectedRepository(), Cipher()
            ).execute(
                GetDatabaseConnectionQuery(
                    project_id=lifecycle.project_id, resource_id=lifecycle.id
                )
            )
        )
    assert error.value.code == "resource_type_unsupported"


def test_connection_encodes_credential_components_without_exposing_repr():
    resource_id, project_id, user_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    lifecycle = Resource(
        id=resource_id,
        project_id=project_id,
        environment_id=uuid4(),
        owner_id=user_id,
        installation_id=uuid4(),
        name=ResourceName("feature-db"),
        specification=DatabaseSpecification(
            "postgres", "16", "local", "small", 500, 512 * 1024**2, 1024**3
        ),
        lease=ResourceLease(now - timedelta(minutes=5), now + timedelta(hours=1), 7200),
        desired_state=DesiredState.RUNNING,
        status=ResourceStatus.READY,
        revision=1,
        generation=1,
        endpoint=ResourceEndpoint("::1", 5432),
    )

    class ConnectedRepository:
        async def get_for_update(self, **kwargs):
            assert kwargs == {
                "resource_id": resource_id,
                "project_id": project_id,
                "shared_lock": True,
            }
            return lifecycle

        async def current_time(self):
            return now

        async def connection(self, **kwargs):
            assert kwargs["resource_id"] == resource_id
            assert kwargs["project_id"] == project_id
            assert "now" not in kwargs
            return ResourceConnectionSecret(resource_id, b"encrypted", "key-1")

    class Cipher:
        def decrypt(self, actual_id, ciphertext, key_id):
            assert (actual_id, ciphertext, key_id) == (resource_id, b"encrypted", "key-1")
            return DatabaseCredentials(
                user="user@name",
                database="db/name",
                password="pass:word",
                administrator_password="private-admin",
            )

    result = asyncio.run(
        GetDatabaseConnectionHandler(
            ConnectedRepository(), ConnectedRepository(), Cipher()
        ).execute(GetDatabaseConnectionQuery(project_id=project_id, resource_id=resource_id))
    )
    assert result.connection_string == ("postgresql://user%40name:pass%3Aword@[::1]:5432/db%2Fname")
    assert "pass:word" not in repr(result)


def test_missing_connection_secret_is_translated_by_the_handler():
    resource_id = uuid4()
    now = datetime.now(UTC)
    lifecycle = Resource(
        id=resource_id,
        project_id=uuid4(),
        environment_id=uuid4(),
        owner_id=uuid4(),
        installation_id=uuid4(),
        name=ResourceName("feature-db"),
        specification=DatabaseSpecification(
            "postgres", "16", "local", "small", 500, 512 * 1024**2, 1024**3
        ),
        lease=ResourceLease(now - timedelta(minutes=5), now + timedelta(hours=1), 7200),
        desired_state=DesiredState.RUNNING,
        status=ResourceStatus.READY,
        revision=1,
        generation=1,
        endpoint=ResourceEndpoint("db.internal", 5432),
    )

    class ConnectedRepository:
        async def get_for_update(self, **_kwargs):
            return lifecycle

        async def current_time(self):
            return now

        async def connection(self, **_kwargs):
            return None

    class Cipher:
        def decrypt(self, *_args):
            raise AssertionError("Missing credentials must not be decrypted")

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            GetDatabaseConnectionHandler(
                ConnectedRepository(), ConnectedRepository(), Cipher()
            ).execute(
                GetDatabaseConnectionQuery(project_id=lifecycle.project_id, resource_id=resource_id)
            )
        )
    assert error.value.code == "resource_not_ready"
